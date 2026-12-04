"""Live Talk-back: a spoken study conversation with Gemini Live.

Like a voice call with a tutor: the tutor asks the cards, listens, can be
interrupted mid-sentence, explains, and saves a result for each card through
a tool call (record_answer), so ratings land in the schedule like any review.
The phone has the same flow in mobile/src/features/liveTutor.ts.

This is the protocol and the timing only. The WebSocket and the audio are
passed in, so the flow can be tested without a network or a microphone. The
"ai" Edge Function hands out the one-use token and the set-up (ai.start_live,
supabase/functions/ai/live.ts); the audio goes straight to Google.

Threads: the socket is read on a worker thread, and the Tk page calls tick()
from after() a few times a second. tick() runs the clock and hands back the
ratings to save (take_ratings), so the store is only touched on the UI thread.
"""

import json
import math
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

from . import speechgate

# Ephemeral (one-use) tokens only work on the v1alpha Live endpoint, as in Google's SDK.
LIVE_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained"
MIC_RATE = 16000
MODEL_RATE = 24000
START_LINE = "(The learner pressed Start and is listening. Greet them in one short line and ask the first card.)"
LAST_MINUTE_LINE = "(About one minute is left. After the current card, give the short summary, say goodbye and call end_session.)"
OUTCOMES = ("right", "close", "wrong", "skipped")
# How much clear speech from the learner counts as an answer when the
# transcript hasn't caught up yet; shorter is a cough or a click.
ANSWER_SPEECH_MS = 200
# record_answer's reply when the learner hasn't said anything since the card was asked. Same text on the phone.
NOT_ANSWERED = "not saved: the learner has not answered this card yet. Say nothing more now and wait for their answer. Don't ask the card again, and never answer for them or reuse an earlier answer."
# With app turns, how long the learner can stay quiet after a question before
# the tutor offers (once) to repeat it, give a hint or skip.
QUIET_NUDGE_S = 15.0
QUIET_LINE = "(The learner has gone quiet and hasn't answered this card yet, so don't judge or record it. In one short, kind line, offer to repeat the question, give a hint, or skip it. Then wait.)"
# App turns: how much clear speech, after the gate opens, makes it a turn for
# the tutor. A shorter sound (a click, a breath) is dropped, so it can't give
# the tutor a turn in which it "hears" an answer nobody gave.
TURN_MIN_MS = 120.0
# App turns: once the gate has closed (HANG_MS of quiet), the turn is only
# handed to the tutor after this much more quiet, so a learner who stops to
# think isn't judged on half an answer. A longer answer waits less.
END_GRACE_MS = 800.0
END_GRACE_LONG_MS = 300.0
LONG_TURN_MS = 1500.0
# After a save, speech only counts as the next card's answer once the tutor has
# moved on: its turn ended, or it started asking. This caps that wait in case
# neither message comes.
STALE_MAX_S = 4.0
# Cut off with at least this much of its turn unplayed, the tutor is told what the learner actually heard.
CUT_OFF_MS = 500


def cut_off_note(heard):
    """What the tutor is told when the learner talked over it. Gemini writes a
    whole turn long before it has played, so it believed the learner had heard
    every word: a question cut off halfway counted as asked, and it went on to
    the next card, or judged the learner's "sorry?" (or their last answer) as
    the answer. Same text on the phone."""
    said = f'the learner only heard "{heard}\u2026" and none of the rest' if heard else "the learner heard none of what you just said"
    return f"(You were cut off: {said}. Respond to what they say now. Judge it only if it is a real answer to the card you were asking; if they didn't hear the question, ask it again.)"


def app_turns(setup):
    """True when the set-up turns Google's voice detection off, so the app
    says when the learner starts and stops talking (live.ts APP_TURNS)."""
    config = setup.get("realtimeInputConfig") if isinstance(setup, dict) else None
    detection = config.get("automaticActivityDetection") if isinstance(config, dict) else None
    return isinstance(detection, dict) and detection.get("disabled") is True


_NOT_SPOKEN = re.compile(r"<!--.*?(?:-->|$)|<[^>]*(?:>|$)|\[[^\]]*(?:\]|$)|\([^)]*(?:\)|$)|\{[^}]*(?:\}|$)|\*[^*]*(?:\*|$)", re.S)


def spoken(text):
    """A caption without notes that aren't words, such as the tutor's
    "<!-- Silence, waiting for learner -->" or "(pause)", or markers like
    "{cont}" or "<noise>" in the transcript of the learner; unclosed ones are
    dropped too, since the rest may still be on its way."""
    return tidy(_NOT_SPOKEN.sub(" ", text)).strip()


def heard_part(line, played):
    """The start of `line`, in proportion to how much of the turn played."""
    words = [word for word in line.split(" ") if word]
    return " ".join(words[: math.floor(len(words) * max(0.0, min(1.0, played)))])


def live_assessment(outcome):
    """The schedule rating for a tutor's verdict, as answer_assessment() shapes it; None for skipped."""
    detail = "Judged by the live AI tutor."
    if outcome == "right":
        return {"score": 80, "quality": 4, "label": "Right (AI tutor)", "bucket": "Good", "repetitions": 2, "detail": detail}
    if outcome == "close":
        return {"score": 50, "quality": 3, "label": "Nearly (AI tutor)", "bucket": "Review", "repetitions": 3, "detail": detail}
    if outcome == "wrong":
        return {"score": 10, "quality": 1, "label": "Not yet (AI tutor)", "bucket": "Again", "repetitions": 5, "detail": detail}
    return None


def close_text(code=None, reason=""):
    """Friendly text for a socket that closed before the conversation ended."""
    why = (reason or "").lower()
    if code == 1008 or "quota" in why or "resource" in why:
        return "The AI tutor is busy right now. Try again in a minute, or use classic Talk-back."
    if "token" in why or "auth" in why or "expired" in why:
        return "The conversation couldn't be started. Try again."
    return "The connection to the AI tutor dropped. Your answers so far are saved."


def pcm_seconds(data_b64, rate):
    """How long base64 16-bit mono PCM plays for."""
    data = data_b64.rstrip("=")
    return (len(data) * 3 // 4) / 2 / rate


def next_card(cards, done):
    """What record_answer tells the tutor to ask next: the first card, in
    order, without a result yet. Saying so each time keeps it from asking
    a card twice (it lost its place after being talked over)."""
    for key in cards:
        if key not in done:
            return key
    return "none: every card is done, so give the summary"


def next_reply(cards, done, result):
    """record_answer's reply: the result, the next card's key and its question."""
    key = next_card(cards, done)
    reply = {"result": result, "next": key}
    question = getattr(cards.get(key), "front", "")
    if isinstance(question, str) and question:
        reply["question"] = question
    return reply


def tidy(text):
    return re.sub(r"\s+", " ", text)


@dataclass
class LiveResult:
    key: str
    card: object
    outcome: str
    said: str = ""


@dataclass
class Snapshot:
    phase: str  # connecting, live, done, error
    speaking: str  # "tutor", "you" or ""
    tutor_line: str
    you_line: str
    muted: bool
    results: list = field(default_factory=list)
    total: int = 0
    seconds_left: int = 0
    error: str = ""


class LiveTutor:
    """One conversation. open_socket(url) returns an object with send(text),
    recv() (blocks; returns text or bytes, raises when the socket closes) and
    close(); audio is a liveaudio.LiveAudio (start(on_mic), set_muted, play,
    clear, stop)."""

    _DEFAULT_GATE = object()

    def __init__(self, token, setup, cards, minutes, open_socket, audio, now=time.monotonic, threaded=True, gate=_DEFAULT_GATE):
        self.token = token
        self.setup = setup
        self.cards = dict(cards)
        self.minutes = minutes
        self.open_socket = open_socket
        self.audio = audio
        self.now = now
        self.threaded = threaded
        self.lock = threading.RLock()
        self.phase = "connecting"
        self.socket = None
        self.speech_until = 0.0
        self.started_at = 0.0
        self.end_at = None
        self.warned = False
        self.ending = False
        self.tutor_line = ""
        self.you_line = ""
        self.tutor_turn_open = False
        self.you_fresh = True
        self.you_heard_at = -10.0
        # What the learner has said since the last saved card: clear speech the
        # gate let through, and words in the transcript. A card is only saved
        # once the learner has said something, so the tutor can't "answer" the
        # next card with the previous answer while the learner is quiet.
        self.heard_ms = 0.0
        self.heard_words = False
        # The current tutor turn on the playback timeline: when its first words play and how long all of it lasts.
        self.turn_start = None
        self.turn_ms = 0.0
        # The last caption with words in it, shown while a new turn has none yet.
        self.last_tutor_line = ""
        # Speech before the tutor starts asking the next card doesn't count as its answer.
        self.fresh_card = False
        # When the last card was saved, while the tutor may still be talking in
        # the same turn (its verdict, then the next question). Speech that
        # starts in this window isn't the next card's answer: it is "thanks" or
        # "okay", said before the question. Cleared once the tutor's turn ends
        # or it starts on the next card.
        self.stale_since = None
        # The gate's current opening started outside that window, so its speech can answer the card.
        self.open_counts = True
        # App turns: the learner's turn. pending: the gate is open but it may be
        # a click, so its audio is held back; live: activityStart sent; ending:
        # the gate closed, and the turn ends unless they carry on talking.
        self.turn = "idle"
        self.turn_loud_ms = 0.0
        self.turn_quiet_ms = 0.0
        self.turn_buffer = []
        self.turn_counts = True
        self.turn_barge = False
        # How loud the learner's speech usually is, for the boost (dBFS).
        self.speech_db = speechgate.BOOST_TARGET_DB
        # App turns (Google's voice detection off): the gate's opening and
        # closing are the learner's turns, sent as activityStart and activityEnd.
        self.app_turns = app_turns(setup)
        self.learner_talking = False
        self.learner_at = 0.0
        self.nudged = False
        self.muted = False
        self.results = []
        self.pending = []
        self.error = ""
        # Keeps noise and echo from reaching the tutor (speechgate.py); None sends the microphone as it is.
        self.gate = speechgate.SpeechGate(MIC_RATE) if gate is LiveTutor._DEFAULT_GATE else gate

    # ------------------------------------------------------------ controls
    def start(self):
        url = f"{LIVE_URL}?access_token={urllib.parse.quote(self.token, safe='')}"
        if self.threaded:
            threading.Thread(target=self._run, args=(url,), name="live-tutor", daemon=True).start()
        else:
            self._connect(url)

    def _connect(self, url):
        try:
            socket = self.open_socket(url)
        except Exception:  # noqa: BLE001 - any failure to connect reads the same to people
            self.fail("The AI tutor couldn't be reached. Check the internet connection.")
            return None
        with self.lock:
            if self.phase != "connecting":
                self._close(socket)
                return None
            self.socket = socket
        self.send({"setup": self.setup})
        return socket

    def _run(self, url):
        socket = self._connect(url)
        while socket is not None and self.socket is socket:
            try:
                data = socket.recv()
            except Exception as error:  # noqa: BLE001 - the socket closed
                self.closed(socket, getattr(getattr(error, "rcvd", None), "code", None), getattr(getattr(error, "rcvd", None), "reason", "") or "")
                return
            self.receive(data)

    def set_muted(self, muted):
        with self.lock:
            if self.phase != "live" or muted == self.muted:
                return
            self.muted = muted
            if self.gate is not None:
                self.gate.reset()
            talking = self.turn in ("live", "ending")
            self.learner_talking = False
            self.turn = "idle"
            self.turn_buffer = []
        self.audio.set_muted(muted)
        # Tells the tutor the speaker went quiet, so a half-said answer is still heard.
        if muted and self.app_turns:
            if talking:
                self.send({"realtimeInput": {"activityEnd": {}}})
        elif muted:
            self.send({"realtimeInput": {"audioStreamEnd": True}})

    def stop(self):
        """Ends now (the End button, leaving the page). Saved ratings stay."""
        if self.phase not in ("done", "error"):
            self.finish()

    def tick(self):
        """The clock: a wrap-up a minute before the end, then hang up. Call it a few times a second."""
        if self.phase != "live":
            return
        if self.end_at is not None and self.now() >= self.end_at:
            self.finish()
            return
        left = self.seconds_left()
        if left <= 60 and not self.warned:
            self.wrap_up(LAST_MINUTE_LINE)
        if left <= 0:
            self.finish()
            return
        self.nudge_if_quiet()

    def nudge_if_quiet(self):
        """With app turns, the tutor only speaks after the learner does, so a
        learner who is stuck would sit in silence: after a while, have it
        offer (once) to repeat the question, give a hint or skip."""
        with self.lock:
            if not self.app_turns or self.nudged or self.muted or self.ending or self.learner_talking or self.speech_until <= 0:
                return
            if self.now() - max(self.speech_until, self.learner_at) < QUIET_NUDGE_S:
                return
            self.nudged = True
        self.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": QUIET_LINE}]}], "turnComplete": True}})

    def take_ratings(self):
        """[(card, outcome)] saved by the tutor since the last call, to schedule on the UI thread."""
        with self.lock:
            ready, self.pending = self.pending, []
        return ready

    # ------------------------------------------------------------- incoming
    def closed(self, socket=None, code=None, reason=""):
        with self.lock:
            if socket is not None and self.socket is not socket:
                return
            self.socket = None
            if self.phase in ("done", "error"):
                return
            ending, connecting = self.ending, self.phase == "connecting"
        if ending:
            self.finish()
        else:
            self.fail(close_text(code, reason or "start") if connecting else close_text(code, reason))

    def receive(self, data):
        try:
            message = json.loads(bytes(data).decode("utf-8") if isinstance(data, (bytes, bytearray, memoryview)) else str(data))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(message, dict):
            return
        if "setupComplete" in message:
            self.begin()
        if isinstance(message.get("serverContent"), dict):
            self.content(message["serverContent"])
        if isinstance(message.get("toolCall"), dict):
            self.tool_call(message["toolCall"])
        if "goAway" in message:
            self.wrap_up(LAST_MINUTE_LINE)

    def begin(self):
        with self.lock:
            if self.phase != "connecting":
                return
            self.phase = "live"
            self.started_at = self.now()
        # The microphone and speakers first, then the greeting, as on the
        # phone: the tutor's first words never arrive before the player is up.
        try:
            self.audio.start(self.mic)
        except Exception:  # noqa: BLE001 - no microphone, no permission, a busy device
            self.fail("The microphone couldn't be started. Check that MemoryPal may use it in your computer's privacy settings.")
            return
        if self.phase != "live":
            # Ended (End, leaving the page) while the microphone was opening:
            # that stop came before the streams existed, so close them now
            # rather than leave the microphone on.
            try:
                self.audio.stop()
            except Exception:  # noqa: BLE001 - already stopped
                pass
            return
        self.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": START_LINE}]}], "turnComplete": True}})

    def mic(self, data_b64):
        if self.phase != "live" or self.muted:
            return
        out = []
        with self.lock:
            now = self.now()
            barge = self.tutor_audible()
            was_open = self.gate is not None and self.gate.open
            chunks = self.gate.process(data_b64, barge) if self.gate is not None else [data_b64]
            is_open = self.gate is not None and self.gate.open
            ms = pcm_seconds(data_b64, MIC_RATE) * 1000
            loud = is_open and self.gate.last_loud
            if loud:
                self.speech_db += (self.gate.last_db - self.speech_db) * 0.05
                # The picture shows "you" from what the tutor really hears, not the later transcript.
                self.you_heard_at = now
            if is_open:
                self.learner_at = now
                self.nudged = False
            if is_open and not was_open:
                self.open_counts = not self.in_stale_window()
            if self.app_turns and self.gate is not None:
                out = self.app_turn(chunks, is_open, loud, ms, barge)
            else:
                if loud and self.open_counts:
                    self.heard_ms += ms
                out = [("audio", chunk) for chunk in chunks]
            gain = speechgate.boost_db(self.speech_db) if self.gate is not None else 0.0
        clear = False
        for kind, chunk in out:
            if kind == "audio":
                self.send({"realtimeInput": {"audio": {"data": speechgate.amplify(chunk, gain), "mimeType": f"audio/pcm;rate={MIC_RATE}"}}})
            elif kind == "clear":
                clear = True
            else:
                self.send({"realtimeInput": {kind: {}}})
        if clear:
            self.audio.clear()

    def app_turn(self, chunks, is_open, loud, ms, barge):
        """With app turns only the learner's own turns go to the tutor: a turn
        starts once the gate has let through a little real speech (with the half
        second before it) and ends once they have been quiet for a moment longer
        than the gate's own pause. Nothing else is sent, so noise, echo or a
        short pause to think can't start a turn, cut the tutor off, or hand it
        half an answer. Returns what to send, in order. Call with the lock held."""
        if is_open and self.turn == "idle":
            self.turn = "pending"
            self.turn_loud_ms = 0.0
            self.turn_quiet_ms = 0.0
            self.turn_buffer = []
            self.turn_counts = self.open_counts
            # Talking over the tutor already took BARGE_MS of speech to open the gate.
            self.turn_barge = barge
        elif is_open and self.turn == "ending":
            # A pause inside the same answer: carry on with the same turn.
            self.turn = "live"
            self.turn_quiet_ms = 0.0
        if loud:
            self.turn_loud_ms += ms
        out = [("audio", chunk) for chunk in chunks]
        if self.turn == "pending":
            if not is_open:
                # A click or a breath: nothing goes to the tutor.
                self.turn = "idle"
                self.turn_buffer = []
                self.learner_talking = False
                return []
            self.turn_buffer.extend(chunks)
            self.learner_talking = True
            if self.turn_loud_ms < TURN_MIN_MS and not self.turn_barge:
                return []
            self.turn = "live"
            out = [("activityStart", None)] + [("audio", chunk) for chunk in self.turn_buffer]
            if self.turn_barge:
                # The tutor stops at once, not when Google's "interrupted" gets back.
                self.speech_until = min(self.speech_until, self.now())
                out.insert(0, ("clear", None))
            if self.turn_counts:
                self.heard_ms += self.turn_loud_ms
            self.turn_buffer = []
        elif self.turn == "live":
            if loud and self.turn_counts:
                self.heard_ms += ms
            if not is_open:
                self.turn = "ending"
                self.turn_quiet_ms = 0.0
        elif self.turn == "ending":
            self.turn_quiet_ms += ms
        else:
            return []
        self.learner_talking = True
        grace = END_GRACE_LONG_MS if self.turn_loud_ms >= LONG_TURN_MS else END_GRACE_MS
        if self.turn == "ending" and self.turn_quiet_ms >= grace:
            self.turn = "idle"
            self.learner_talking = False
            out.append(("activityEnd", None))
        return out

    def in_stale_window(self):
        return self.stale_since is not None and self.now() - self.stale_since < STALE_MAX_S

    def tutor_audible(self):
        """True while the tutor's voice (or its echo) may still be on the microphone."""
        return self.now() < self.speech_until + speechgate.ECHO_TAIL_MS / 1000

    def content(self, content):
        if self.phase != "live":
            return
        clear = False
        note = None
        with self.lock:
            heard = (content.get("inputTranscription") or {}).get("text") if isinstance(content.get("inputTranscription"), dict) else None
            if isinstance(heard, str) and heard:
                # The learner's first words after the tutor spoke start a fresh line.
                if self.you_fresh:
                    self.you_fresh = False
                    self.you_line = ""
                self.you_line = tidy(self.you_line + heard).lstrip()
                self.you_heard_at = self.now()
                if re.search(r"[^\W_]", heard):
                    self.heard_words = True
            turn = content.get("modelTurn") if isinstance(content.get("modelTurn"), dict) else {}
            for part in turn.get("parts") or []:
                audio = ((part or {}).get("inlineData") or {}).get("data") if isinstance(part, dict) else None
                if isinstance(audio, str) and audio:
                    if self.fresh_card:
                        # Still the turn that saved the last card: the tutor is starting on the next one, so
                        # only what the learner says from here answers it. In a later turn, the tutor had
                        # asked the card before saving the last one, and this is its verdict on their answer.
                        self.fresh_card = False
                        if self.in_stale_window():
                            self.heard_ms = 0.0
                            self.heard_words = False
                        self.stale_since = None
                    self.open_tutor_turn()
                    self.audio.play(audio)
                    seconds = pcm_seconds(audio, MODEL_RATE)
                    start = max(self.speech_until, self.now())
                    if self.turn_start is None:
                        self.turn_start = start
                    self.turn_ms += seconds * 1000
                    self.speech_until = start + seconds
            said = (content.get("outputTranscription") or {}).get("text") if isinstance(content.get("outputTranscription"), dict) else None
            if isinstance(said, str) and said:
                self.open_tutor_turn()
                self.tutor_line = tidy(self.tutor_line + said).lstrip()
            if content.get("interrupted"):
                # The learner spoke over the tutor: drop what hasn't been played,
                # and say how much they heard (read with their words, not a turn of its own).
                clear = True
                if self.turn_start is None:
                    played = self.turn_ms
                else:
                    played = max(0.0, min(self.turn_ms, (self.now() - self.turn_start) * 1000))
                if self.tutor_turn_open and self.turn_ms - played >= CUT_OFF_MS:
                    note = cut_off_note(heard_part(spoken(self.tutor_line), played / self.turn_ms if self.turn_ms else 0.0))
                self.speech_until = min(self.speech_until, self.now())
            if content.get("turnComplete") or content.get("interrupted"):
                self.tutor_turn_open = False
                self.stale_since = None
        if note:
            self.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": note}]}], "turnComplete": False}})
        if clear:
            self.audio.clear()

    def open_tutor_turn(self):
        if self.tutor_turn_open:
            return
        self.tutor_turn_open = True
        self.you_fresh = True
        self.last_tutor_line = spoken(self.tutor_line) or self.last_tutor_line
        self.tutor_line = ""
        self.turn_start = None
        self.turn_ms = 0.0

    def tool_call(self, call):
        responses = []
        for fn in call.get("functionCalls") or []:
            fn = fn if isinstance(fn, dict) else {}
            name = str(fn.get("name") or "")
            response = {"result": "unknown tool"}
            if name == "record_answer":
                response = self.record(fn.get("args") if isinstance(fn.get("args"), dict) else {})
            elif name == "end_session":
                response = {"result": "ok"}
                self.end_after_speech()
            responses.append({"id": fn.get("id"), "name": name, "response": {**response, "scheduling": "SILENT"}})
        if responses:
            self.send({"toolResponse": {"functionResponses": responses}})

    def record(self, args):
        key = str(args.get("card") or "").strip()
        outcome = str(args.get("result") or "").strip().lower()
        card = self.cards.get(key)
        if card is None or outcome not in OUTCOMES:
            return {"result": "error: unknown card key or result"}
        said = tidy(args["said"]).strip()[:200] if isinstance(args.get("said"), str) else ""
        result = LiveResult(key, card, outcome, said)
        with self.lock:
            if not self.learner_answered():
                # Nothing said since the last saved card: the tutor is guessing,
                # often from the previous answer. Keep the card open and have it wait.
                done = {item.key for item in self.results}
                if key in done:
                    return next_reply(self.cards, done, "already saved")
                return {"result": NOT_ANSWERED, "next": key}
            self.heard_ms = 0.0
            self.heard_words = False
            self.fresh_card = True
            self.stale_since = self.now()
            if said:
                # Show what the tutor understood rather than the raw transcript,
                # which mishears more than the tutor does.
                self.you_line = said
                self.you_fresh = True
            # A card the tutor comes back to keeps its latest result, and is rated once.
            for index, item in enumerate(self.results):
                if item.key == key:
                    self.results[index] = result
                    break
            else:
                self.results.append(result)
                if outcome != "skipped":
                    self.pending.append((card, outcome))
            done = {item.key for item in self.results}
        return next_reply(self.cards, done, "saved")

    def learner_answered(self):
        """True once the learner has said something since the last saved card.
        With the gate, only speech it let through counts: that is all the tutor
        heard, and the transcript of the previous answer often arrives after
        that card was saved, which made the next card look answered."""
        if self.gate is not None:
            return self.heard_ms >= ANSWER_SPEECH_MS
        return self.heard_words

    # -------------------------------------------------------------- timing
    def seconds_left(self):
        if not self.started_at:
            return int(self.minutes * 60)
        return max(0, round(self.minutes * 60 - (self.now() - self.started_at)))

    def wrap_up(self, line):
        with self.lock:
            if self.warned or self.phase != "live":
                return
            self.warned = True
        # Not a turn of its own: the tutor reads it with the learner's next words.
        self.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": line}]}], "turnComplete": False}})

    def end_after_speech(self):
        with self.lock:
            self.ending = True
            # Let the goodbye finish playing first.
            self.end_at = max(self.speech_until, self.now()) + 0.6

    # ------------------------------------------------------------- endings
    def finish(self):
        with self.lock:
            if self.phase in ("done", "error"):
                return
            self.phase = "done"
        self.teardown()

    def fail(self, error):
        with self.lock:
            if self.phase in ("done", "error"):
                return
            self.phase = "error"
            self.error = error
        self.teardown()

    def teardown(self):
        try:
            self.audio.stop()
        except Exception:  # noqa: BLE001 - already stopped
            pass
        with self.lock:
            socket, self.socket = self.socket, None
        self._close(socket)

    @staticmethod
    def _close(socket):
        if socket is None:
            return
        try:
            socket.close()
        except Exception:  # noqa: BLE001 - already closed
            pass

    def send(self, message):
        socket = self.socket
        if socket is None:
            return
        try:
            socket.send(json.dumps(message))
        except Exception:  # noqa: BLE001 - a closing socket; the reader reports it
            pass

    # ------------------------------------------------------------- reading
    def snapshot(self):
        with self.lock:
            now = self.now()
            tutor = self.phase == "live" and self.speech_until > now
            you = self.phase == "live" and not tutor and now - self.you_heard_at < 1.2
            return Snapshot(
                phase=self.phase,
                speaking="tutor" if tutor else "you" if you else "",
                tutor_line=spoken(self.tutor_line) or self.last_tutor_line,
                you_line=spoken(self.you_line),
                muted=self.muted,
                results=list(self.results),
                total=len(self.cards),
                seconds_left=self.seconds_left(),
                error=self.error,
            )


def open_websocket(url):
    """A Live API socket using the `websockets` package (sync client)."""
    from websockets.sync.client import connect

    return connect(url, open_timeout=20, close_timeout=2, max_size=None, compression=None)
