import base64
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memorypal import ai, liveaudio, livetutor, speechgate  # noqa: E402
from test_ai import ENV, FakeOpener  # noqa: E402


def b64(size):
    return base64.b64encode(bytes(size)).decode("ascii")


class FakeSocket:
    def __init__(self, url):
        self.url, self.sent, self.closed = url, [], False

    def send(self, text):
        self.sent.append(json.loads(text))

    def close(self):
        self.closed = True


class FakeAudio:
    def __init__(self):
        self.played, self.cleared, self.muted, self.stopped, self.on_mic = [], 0, False, False, None

    def start(self, on_mic):
        self.on_mic = on_mic

    def set_muted(self, muted):
        self.muted = muted

    def play(self, data):
        self.played.append(data)

    def clear(self):
        self.cleared += 1

    def stop(self):
        self.stopped = True


def tone(seconds, db):
    """base64 16 kHz PCM: a 220 Hz tone at `db` dBFS."""
    import math
    import struct

    count = int(seconds * 16000)
    amp = 10 ** (db / 20) * 32767 * math.sqrt(2)
    samples = [max(-32768, min(32767, round(amp * math.sin(2 * math.pi * 220 * i / 16000)))) for i in range(count)]
    return base64.b64encode(struct.pack(f"<{count}h", *samples)).decode("ascii")


def audio_message(seconds):
    return {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"data": b64(int(seconds * 48000)), "mimeType": "audio/pcm;rate=24000"}}]}}}


APP_SETUP = {"model": "models/gemini-3.8-live", "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}}}


class Conversation:
    def __init__(self, minutes=10, gate=None, setup=None):
        self.clock = 1000.0
        self.audio = FakeAudio()
        self.cards = {"c1": SimpleNamespace(id="a", front="Capital of France?", back="Paris"), "c2": SimpleNamespace(id="b", front="2 + 2?", back="4")}
        self.tutor = livetutor.LiveTutor("auth_tokens/xyz", setup or {"model": "models/gemini-3.8-live"}, self.cards, minutes, self.open, self.audio, now=lambda: self.clock, threaded=False, gate=gate)
        self.tutor.start()

    def open(self, url):
        self.socket = FakeSocket(url)
        return self.socket

    def server(self, message, binary=False):
        text = json.dumps(message)
        self.tutor.receive(text.encode("utf-8") if binary else text)

    def heard(self, text):
        self.server({"serverContent": {"inputTranscription": {"text": text}}})

    def advance(self, seconds):
        self.clock += seconds
        self.tutor.tick()


class LiveTutorTests(unittest.TestCase):
    def test_connects_sends_setup_then_starts_tutor_and_microphone(self):
        talk = Conversation()
        self.assertIn("BidiGenerateContentConstrained?access_token=auth_tokens%2Fxyz", talk.socket.url)
        self.assertEqual(talk.socket.sent[0], {"setup": {"model": "models/gemini-3.8-live"}})
        self.assertEqual(talk.tutor.snapshot().phase, "connecting")
        talk.server({"setupComplete": {}}, binary=True)
        self.assertEqual(talk.tutor.snapshot().phase, "live")
        self.assertTrue(talk.socket.sent[1]["clientContent"]["turnComplete"])
        talk.audio.on_mic("AQIDBA==")
        self.assertEqual(talk.socket.sent[2], {"realtimeInput": {"audio": {"data": "AQIDBA==", "mimeType": "audio/pcm;rate=16000"}}})

    def test_speech_plays_and_talking_over_it_clears_it(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        for _ in range(10):
            talk.server(audio_message(0.1))
        self.assertEqual(len(talk.audio.played), 10)
        self.assertEqual(talk.tutor.snapshot().speaking, "tutor")
        talk.advance(0.2)
        talk.server({"serverContent": {"interrupted": True}})
        self.assertEqual(talk.audio.cleared, 1)
        self.assertNotEqual(talk.tutor.snapshot().speaking, "tutor")

    def test_captions_follow_each_turn(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        talk.server({"serverContent": {"outputTranscription": {"text": "What is the capital "}}})
        talk.server({"serverContent": {"outputTranscription": {"text": "of France?"}}})
        talk.server({"serverContent": {"turnComplete": True}})
        talk.server({"serverContent": {"inputTranscription": {"text": "Paris"}}})
        snap = talk.tutor.snapshot()
        self.assertEqual((snap.tutor_line, snap.you_line), ("What is the capital of France?", "Paris"))
        talk.server({"serverContent": {"outputTranscription": {"text": "Yes! Next one."}}})
        talk.server({"serverContent": {"inputTranscription": {"text": "Four"}}})
        snap = talk.tutor.snapshot()
        self.assertEqual((snap.tutor_line, snap.you_line), ("Yes! Next one.", "Four"))

    def test_record_answer_rates_each_card_once_and_answers_every_call(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        talk.heard("Paris")
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right", "said": "Paris"}}]}})
        talk.heard("No wait, Lyon")
        talk.server({"toolCall": {"functionCalls": [{"id": "2", "name": "record_answer", "args": {"card": "c1", "result": "wrong"}}, {"id": "3", "name": "record_answer", "args": {"card": "c9", "result": "right"}}]}})
        talk.heard("skip")
        talk.server({"toolCall": {"functionCalls": [{"id": "4", "name": "record_answer", "args": {"card": "c2", "result": "skipped"}}]}})
        self.assertEqual([(card.id, outcome) for card, outcome in talk.tutor.take_ratings()], [("a", "right")])
        self.assertEqual(talk.tutor.take_ratings(), [])
        responses = [r for m in talk.socket.sent if "toolResponse" in m for r in m["toolResponse"]["functionResponses"]]
        self.assertEqual([(r["id"], r["response"]["result"]) for r in responses], [("1", "saved"), ("2", "saved"), ("3", "error: unknown card key or result"), ("4", "saved")])
        self.assertTrue(all(r["response"]["scheduling"] == "SILENT" for r in responses))
        self.assertEqual([r["response"].get("next") for r in responses], ["c2", "c2", None, "none: every card is done, so give the summary"])
        self.assertEqual([(r.card.id, r.outcome) for r in talk.tutor.snapshot().results], [("a", "wrong"), ("b", "skipped")])

    def test_a_card_is_saved_only_once_the_learner_has_said_something(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})

        def call(key, result):
            talk.server({"toolCall": {"functionCalls": [{"id": "x", "name": "record_answer", "args": {"card": key, "result": result, "said": "Paris"}}]}})
            return [m for m in talk.socket.sent if "toolResponse" in m][-1]["toolResponse"]["functionResponses"][0]["response"]

        self.assertEqual(call("c1", "wrong"), {"result": livetutor.NOT_ANSWERED, "next": "c1", "scheduling": "SILENT"})
        talk.heard("Paris")
        self.assertEqual(call("c1", "right")["result"], "saved")
        # Quiet now: the tutor tries to judge the next card from the last answer.
        self.assertEqual(call("c2", "wrong"), {"result": livetutor.NOT_ANSWERED, "next": "c2", "scheduling": "SILENT"})
        self.assertEqual(call("c1", "wrong"), {"result": "already saved", "next": "c2", "question": "2 + 2?", "scheduling": "SILENT"})
        talk.heard(" … ")
        self.assertEqual(call("c2", "wrong")["result"], livetutor.NOT_ANSWERED)
        talk.heard("four")
        self.assertEqual(call("c2", "right")["result"], "saved")
        self.assertEqual([(card.id, outcome) for card, outcome in talk.tutor.take_ratings()], [("a", "right"), ("b", "right")])

    def test_clear_speech_through_the_gate_counts_before_the_transcript(self):
        talk = Conversation(gate=speechgate.SpeechGate())
        talk.server({"setupComplete": {}})
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -60))
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right"}}]}})
        self.assertEqual(talk.tutor.take_ratings(), [])
        self.assertEqual(talk.tutor.snapshot().speaking, "")
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))
        self.assertEqual(talk.tutor.snapshot().speaking, "you")
        talk.server({"toolCall": {"functionCalls": [{"id": "2", "name": "record_answer", "args": {"card": "c1", "result": "right"}}]}})
        self.assertEqual([(card.id, outcome) for card, outcome in talk.tutor.take_ratings()], [("a", "right")])

    def test_a_late_transcript_of_the_last_answer_is_not_an_answer_to_the_next_card(self):
        talk = Conversation(gate=speechgate.SpeechGate())
        talk.server({"setupComplete": {}})
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -60))
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right"}}]}})
        self.assertEqual(len(talk.tutor.take_ratings()), 1)
        # The words for that answer only now arrive; the learner then stays quiet.
        talk.heard("Paris")
        for _ in range(100):
            talk.audio.on_mic(tone(0.02, -60))
        talk.server({"toolCall": {"functionCalls": [{"id": "2", "name": "record_answer", "args": {"card": "c2", "result": "wrong", "said": "Paris"}}]}})
        self.assertEqual(talk.tutor.take_ratings(), [])

    def test_cut_off_mid_question_the_tutor_is_told_how_much_was_heard(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})

        def notes():
            return [m for m in talk.socket.sent if "clientContent" in m and m["clientContent"]["turnComplete"] is False]

        talk.server({"serverContent": {"outputTranscription": {"text": "Next one: what is two plus two, do you think?"}}})
        for _ in range(20):
            talk.server(audio_message(0.1))
        talk.advance(0.5)
        talk.server({"serverContent": {"interrupted": True}})
        self.assertEqual(len(notes()), 1)
        self.assertEqual(notes()[0]["clientContent"]["turns"][0]["parts"][0]["text"], livetutor.cut_off_note("Next one:"))
        # Nearly finished when the learner cut in: nothing to say.
        talk.server({"serverContent": {"outputTranscription": {"text": "Right, well done."}}})
        for _ in range(10):
            talk.server(audio_message(0.1))
        talk.advance(0.8)
        talk.server({"serverContent": {"interrupted": True}})
        self.assertEqual(len(notes()), 1)
        self.assertEqual(livetutor.heard_part("a b c d", 0.5), "a b")
        self.assertIn("heard none", livetutor.cut_off_note(""))

    def test_app_turns_send_only_the_learners_speech_between_start_and_end(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        self.assertTrue(talk.tutor.app_turns)
        talk.server({"setupComplete": {}})
        sent = len(talk.socket.sent)
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -60))
        # Room noise: nothing at all goes to the tutor.
        self.assertEqual(talk.socket.sent[sent:], [])
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))
        for _ in range(110):
            talk.audio.on_mic(tone(0.02, -60))
        kinds = [next(iter(m["realtimeInput"])) for m in talk.socket.sent[sent:]]
        self.assertEqual(kinds[0], "activityStart")
        self.assertEqual(kinds[-1], "activityEnd")
        self.assertEqual(set(kinds[1:-1]), {"audio"})
        # The half second before the gate opened went too, so first words aren't lost.
        self.assertGreater(len(kinds), 30)
        self.assertEqual(kinds.count("activityStart"), 1)

    def test_app_turns_echo_while_the_tutor_talks_is_not_sent(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        for _ in range(20):
            talk.server(audio_message(0.1))
        sent = len(talk.socket.sent)
        # Echo as loud as normal speech, but short: not a barge-in.
        for _ in range(20):
            talk.audio.on_mic(tone(0.02, -30))
        self.assertEqual(talk.socket.sent[sent:], [])

    def test_muting_mid_answer_ends_the_learners_turn(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))
        talk.tutor.set_muted(True)
        self.assertEqual(talk.socket.sent[-1], {"realtimeInput": {"activityEnd": {}}})

    def _marks(self, talk, sent):
        return [k for m in talk.socket.sent[sent:] for k in m.get("realtimeInput", {}) if k in ("activityStart", "activityEnd")]

    def test_app_turns_a_pause_to_think_does_not_hand_over_half_an_answer(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        sent = len(talk.socket.sent)
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -60))
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))  # "it's, um"
        for _ in range(85):
            talk.audio.on_mic(tone(0.02, -60))  # 1.7 s to think: the gate closes, the turn doesn't end
        self.assertEqual(self._marks(talk, sent), ["activityStart"])
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))  # "Paris"
        for _ in range(110):
            talk.audio.on_mic(tone(0.02, -60))
        self.assertEqual(self._marks(talk, sent), ["activityStart", "activityEnd"])

    def test_app_turns_a_click_is_never_a_turn(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -60))
        sent = len(talk.socket.sent)
        for _ in range(int(speechgate.OPEN_MS / 20 + livetutor.TURN_MIN_MS / 20 - 2)):
            talk.audio.on_mic(tone(0.02, -20))
        for _ in range(120):
            talk.audio.on_mic(tone(0.02, -60))
        self.assertEqual(talk.socket.sent[sent:], [])
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right"}}]}})
        self.assertEqual(talk.tutor.take_ratings(), [])

    def test_app_turns_okay_after_a_save_before_the_next_question_is_not_its_answer(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -60))
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))  # "Paris"
        for _ in range(110):
            talk.audio.on_mic(tone(0.02, -60))
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right"}}]}})
        self.assertEqual(len(talk.tutor.take_ratings()), 1)
        # "okay", a whole turn, before the tutor asks the next card.
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -20))
        for _ in range(110):
            talk.audio.on_mic(tone(0.02, -60))
        talk.server(audio_message(1))  # "What's 2 + 2?"
        talk.server({"serverContent": {"turnComplete": True}})
        talk.server({"toolCall": {"functionCalls": [{"id": "2", "name": "record_answer", "args": {"card": "c2", "result": "right", "said": "Paris"}}]}})
        self.assertEqual(talk.tutor.take_ratings(), [])

    def test_app_turns_talking_over_the_tutor_stops_it_straight_away(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -60))
        for _ in range(30):
            talk.server(audio_message(0.1))
        talk.clock += 0.5
        sent = len(talk.socket.sent)
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -15))
        self.assertEqual(self._marks(talk, sent), ["activityStart"])
        self.assertEqual(talk.audio.cleared, 1)

    def test_quiet_speech_is_made_louder_normal_speech_is_left_alone(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        for _ in range(40):
            talk.audio.on_mic(tone(0.02, -65))
        for _ in range(200):
            talk.audio.on_mic(tone(0.02, -42))
        sent = [m["realtimeInput"]["audio"]["data"] for m in talk.socket.sent if "audio" in m.get("realtimeInput", {})]
        self.assertGreater(speechgate.level_db(base64.b64decode(sent[-1])), -34)
        loud = tone(0.02, -20)
        self.assertEqual(speechgate.amplify(loud, speechgate.boost_db(-20)), loud)
        clipped = base64.b64decode(speechgate.amplify(base64.b64encode(bytes([0x00, 0x40, 0x00, 0xC0])).decode(), 12))
        self.assertEqual(list(clipped), [0xFF, 0x7F, 0x00, 0x80])

    def test_a_quiet_learner_gets_one_nudge(self):
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})

        def nudges():
            return [m for m in talk.socket.sent if "clientContent" in m and m["clientContent"]["turns"][0]["parts"][0]["text"] == livetutor.QUIET_LINE]

        talk.advance(30)
        self.assertEqual(nudges(), [])  # the tutor hasn't spoken yet
        talk.server(audio_message(2))
        talk.advance(2 + livetutor.QUIET_NUDGE_S - 1)
        self.assertEqual(nudges(), [])
        talk.advance(1.5)
        self.assertEqual(len(nudges()), 1)
        self.assertTrue(nudges()[0]["clientContent"]["turnComplete"])
        talk.advance(60)
        self.assertEqual(len(nudges()), 1)
        # After the learner speaks, a later silence can be nudged again.
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))
        talk.advance(livetutor.QUIET_NUDGE_S + 2)
        self.assertEqual(len(nudges()), 1)  # still talking: the gate hasn't closed
        for _ in range(110):
            talk.audio.on_mic(tone(0.02, -60))
        talk.advance(livetutor.QUIET_NUDGE_S + 2)
        self.assertEqual(len(nudges()), 2)

    def test_older_setups_keep_googles_voice_detection(self):
        talk = Conversation(gate=speechgate.SpeechGate())
        self.assertFalse(talk.tutor.app_turns)
        talk.server({"setupComplete": {}})
        talk.audio.on_mic(tone(0.02, -60))
        self.assertIn("audio", talk.socket.sent[-1]["realtimeInput"])
        talk.advance(60)
        self.assertFalse(any("clientContent" in m and m["clientContent"]["turns"][0]["parts"][0]["text"] == livetutor.QUIET_LINE for m in talk.socket.sent))

    def test_notes_the_tutor_wasnt_meant_to_say_are_kept_off_the_caption(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        talk.server({"serverContent": {"outputTranscription": {"text": "What is 2 + 2?"}}})
        talk.server({"serverContent": {"turnComplete": True}})
        talk.server({"serverContent": {"outputTranscription": {"text": "<!-- Silence, waiting "}}})
        self.assertEqual(talk.tutor.snapshot().tutor_line, "What is 2 + 2?")
        talk.server({"serverContent": {"outputTranscription": {"text": "for learner --> Take your time."}}})
        self.assertEqual(talk.tutor.snapshot().tutor_line, "Take your time.")
        self.assertEqual(livetutor.spoken("Nice [laughs] one (pause) *smiles* <b>ok</b>"), "Nice one ok")

    def test_the_caption_shows_what_the_tutor_understood_without_markers(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        talk.heard("the capital is {cont} pear is")
        self.assertEqual(talk.tutor.snapshot().you_line, "the capital is pear is")
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right", "said": "Paris"}}]}})
        self.assertEqual(talk.tutor.snapshot().you_line, "Paris")
        talk.heard("four")
        self.assertEqual(talk.tutor.snapshot().you_line, "four")

    def test_an_answer_given_before_the_last_card_was_saved_still_counts(self):
        # The tutor asks c2, the learner answers it, and only then does the
        # tutor save c1 and give its verdict on c2: that answer still counts.
        talk = Conversation(gate=speechgate.SpeechGate(), setup=APP_SETUP)
        talk.server({"setupComplete": {}})
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))
        for _ in range(110):
            talk.audio.on_mic(tone(0.02, -60))
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right"}}]}})
        talk.server({"serverContent": {"turnComplete": True}})  # it had asked c2 before saving c1
        for _ in range(30):
            talk.audio.on_mic(tone(0.02, -20))
        for _ in range(110):
            talk.audio.on_mic(tone(0.02, -60))
        talk.server(audio_message(1))  # the verdict on c2
        talk.server({"toolCall": {"functionCalls": [{"id": "2", "name": "record_answer", "args": {"card": "c2", "result": "right"}}]}})
        self.assertEqual(len(talk.tutor.take_ratings()), 2)

    def test_speech_before_the_next_question_is_not_its_answer(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        talk.heard("Paris")
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c1", "result": "right"}}]}})
        talk.heard("cool thanks")  # after the verdict, before the next card
        talk.server(audio_message(1))  # the tutor asks the next card
        talk.server({"toolCall": {"functionCalls": [{"id": "2", "name": "record_answer", "args": {"card": "c2", "result": "wrong"}}]}})
        self.assertEqual(len(talk.tutor.take_ratings()), 1)
        talk.heard("four")
        talk.server({"toolCall": {"functionCalls": [{"id": "3", "name": "record_answer", "args": {"card": "c2", "result": "right"}}]}})
        self.assertEqual(len(talk.tutor.take_ratings()), 1)

    def test_the_greeting_waits_for_the_microphone_and_speakers(self):
        talk = Conversation()
        order = []
        talk.audio.start = lambda on_mic: order.append(("audio", any("clientContent" in m for m in talk.socket.sent)))
        talk.server({"setupComplete": {}})
        self.assertEqual(order, [("audio", False)])
        self.assertIn("Greet them", json.dumps([m for m in talk.socket.sent if "clientContent" in m]))

    def test_end_session_lets_the_goodbye_play_then_hangs_up(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        talk.server(audio_message(0.5))
        talk.server({"toolCall": {"functionCalls": [{"id": "9", "name": "end_session", "args": {}}]}})
        talk.advance(0.3)
        self.assertEqual(talk.tutor.snapshot().phase, "live")
        talk.advance(1.0)
        self.assertEqual(talk.tutor.snapshot().phase, "done")
        self.assertTrue(talk.socket.closed and talk.audio.stopped)

    def test_last_minute_asks_for_a_wrap_up_and_time_up_ends_it(self):
        talk = Conversation(minutes=2)
        talk.server({"setupComplete": {}})
        talk.advance(61)
        wrap = [m for m in talk.socket.sent if m.get("clientContent", {}).get("turnComplete") is False]
        self.assertIn("one minute", json.dumps(wrap))
        talk.advance(60)
        self.assertEqual(talk.tutor.snapshot().phase, "done")

    def test_mute_stops_sending_and_a_dropped_line_keeps_results(self):
        talk = Conversation()
        talk.server({"setupComplete": {}})
        talk.heard("five")
        talk.server({"toolCall": {"functionCalls": [{"id": "1", "name": "record_answer", "args": {"card": "c2", "result": "close"}}]}})
        talk.tutor.set_muted(True)
        self.assertTrue(talk.audio.muted)
        self.assertEqual(talk.socket.sent[-1], {"realtimeInput": {"audioStreamEnd": True}})
        count = len(talk.socket.sent)
        talk.audio.on_mic("AQI=")
        self.assertEqual(len(talk.socket.sent), count)
        talk.tutor.closed(talk.socket, 1006, "")
        snap = talk.tutor.snapshot()
        self.assertEqual(snap.phase, "error")
        self.assertIn("saved", snap.error)
        self.assertEqual([(card.id, outcome) for card, outcome in talk.tutor.take_ratings()], [("b", "close")])

    def test_a_refused_start_says_the_tutor_is_busy(self):
        talk = Conversation()
        talk.tutor.closed(talk.socket, 1008, "Quota exceeded")
        self.assertIn("busy", talk.tutor.snapshot().error)

    def test_a_microphone_that_fails_to_open_is_an_error(self):
        talk = Conversation()
        talk.audio.start = mock.Mock(side_effect=OSError("no device"))
        talk.server({"setupComplete": {}})
        self.assertEqual(talk.tutor.snapshot().phase, "error")
        self.assertIn("microphone", talk.tutor.snapshot().error)

    def test_ending_while_the_microphone_opens_closes_it_again(self):
        talk = Conversation()

        def slow_start(on_mic):
            talk.tutor.stop()  # End pressed while the device was still opening
            talk.audio.stopped = False

        talk.audio.start = slow_start
        talk.server({"setupComplete": {}})
        self.assertEqual(talk.tutor.snapshot().phase, "done")
        self.assertTrue(talk.audio.stopped)

    def test_verdicts_map_to_schedule_ratings(self):
        self.assertEqual(livetutor.live_assessment("right")["quality"], 4)
        self.assertEqual(livetutor.live_assessment("close")["quality"], 3)
        self.assertEqual(livetutor.live_assessment("wrong")["quality"], 1)
        self.assertIsNone(livetutor.live_assessment("skipped"))


@mock.patch.dict(os.environ, ENV)
class StartLiveTests(unittest.TestCase):
    def test_sends_keyed_cards_and_returns_token_setup_and_keys(self):
        opener = FakeOpener({"ok": True, "action": "live", "remaining": 7, "result": {"token": "auth_tokens/t", "setup": {"model": "models/m"}, "minutes": 10}})
        cards = [SimpleNamespace(front=f" Q{i} ", back=f"A{i}") for i in range(45)]
        cards[1] = SimpleNamespace(front="No answer", back=" ")
        started = ai.start_live("token", cards, "Bio", opener=opener)
        sent = opener.sent()
        self.assertEqual((sent["action"], sent["turns"]), ("live", "app"))
        self.assertEqual(len(sent["cards"]), 40)
        self.assertEqual(sent["cards"][:2], [{"key": "c1", "front": "Q0", "back": "A0"}, {"key": "c2", "front": "Q2", "back": "A2"}])
        self.assertEqual(started["keys"]["c2"], 2)
        self.assertEqual((started["token"], started["minutes"], started["remaining"]), ("auth_tokens/t", 10, 7))

    def test_a_used_up_allowance_is_reported(self):
        opener = FakeOpener({"ok": False, "error": "limit_reached"}, status=429)
        with self.assertRaises(ai.AIError) as caught:
            ai.start_live("token", [("Q", "A")], opener=opener)
        self.assertEqual(caught.exception.code, "limit_reached")


class AudioHelperTests(unittest.TestCase):
    def test_resampling_keeps_length_ratios_across_chunks(self):
        for source, target in ((24000, 48000), (48000, 16000), (44100, 16000)):
            converter = liveaudio.Resampler(source, target)
            total = sum(len(converter.convert(bytes(source // 100 * 2))) for _ in range(100))
            self.assertAlmostEqual(total / 2, target, delta=target * 0.01)

    @unittest.skipIf(liveaudio.audioop is None, "needs audioop")
    def test_dropping_to_16_khz_filters_out_hiss_and_keeps_speech(self):
        import math
        import struct

        def tone(freq, seconds=0.5):
            count = int(48000 * seconds)
            return struct.pack(f"<{count}h", *[round(8000 * math.sin(2 * math.pi * freq * i / 48000)) for i in range(count)])

        def loudness(freq):
            converter = liveaudio.Resampler(48000, 16000)
            data = tone(freq)
            out = b"".join(converter.convert(data[i : i + 960]) for i in range(0, len(data), 960))
            return liveaudio.level(out[3200:])  # past the filter's first few samples

        self.assertGreater(loudness(1000), 0.15)
        # 12 kHz can't be shown at 16 kHz; unfiltered it folds back to 4 kHz.
        self.assertLess(loudness(12000), loudness(1000) / 30)

    def test_pure_python_resampling_matches_lengths_too(self):
        with mock.patch.object(liveaudio, "audioop", None):
            for source, target in ((24000, 48000), (48000, 16000)):
                converter = liveaudio.Resampler(source, target)
                total = sum(len(converter.convert(bytes(source // 100 * 2))) for _ in range(100))
                self.assertAlmostEqual(total / 2, target, delta=target * 0.01)

    def test_level_is_zero_for_silence_and_higher_for_speech(self):
        self.assertEqual(liveaudio.level(bytes(960)), 0.0)
        loud = b"".join(int(4000 * (1 if i % 20 < 10 else -1)).to_bytes(2, "little", signed=True) for i in range(480))
        self.assertGreater(liveaudio.level(loud), 0.5)

    def test_microphone_frames_are_cleaned_converted_and_sent_in_tenth_seconds(self):
        sent = []
        audio = liveaudio.LiveAudio()
        audio.apm = mock.Mock()
        audio.AudioFrame = lambda data, rate, channels, frames: SimpleNamespace(data=memoryview(data))
        audio.to_device = liveaudio.Resampler(24000, 48000)
        audio.to_model = liveaudio.Resampler(48000, 16000)
        audio.sending, audio.counts, audio.on_mic = bytearray(), {"tutor": 0, "you": 0}, sent.append
        for _ in range(20):
            audio.process("speaker", bytes(960))
            audio.process("mic", bytes(960))
        self.assertEqual(audio.apm.process_reverse_stream.call_count, 20)
        self.assertEqual(audio.apm.process_stream.call_count, 20)
        self.assertEqual([len(base64.b64decode(chunk)) for chunk in sent], [3200, 3200])
        audio.set_muted(True)
        for _ in range(10):
            audio.process("mic", bytes(960))
        self.assertEqual(len(sent), 2)

    def test_playback_queues_and_clear_drops_it(self):
        audio = liveaudio.LiveAudio()
        audio.to_device = liveaudio.Resampler(24000, 48000)
        audio.play(b64(480))
        out = bytearray(960)
        audio.speak(out, 480, None, None)
        self.assertEqual(audio.jobs.get_nowait()[0], "speaker")
        audio.play(b64(4800))
        audio.clear()
        audio.speak(out, 480, None, None)
        self.assertEqual(bytes(out), bytes(960))


@unittest.skipUnless(liveaudio.available(), "livekit/sounddevice not installed")
class EchoCancellerTests(unittest.TestCase):
    def test_the_echo_canceller_removes_the_tutor_from_the_microphone(self):
        import math
        import random
        import struct

        from livekit import rtc

        apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=True, high_pass_filter=True)
        apm.set_stream_delay_ms(40)
        rate, size, delay = 48000, 480, 1920
        rng = random.Random(1)
        far = [int(8000 * math.sin(i * 2 * math.pi * (300 + 200 * math.sin(i / 4000)) / rate) + rng.gauss(0, 800)) for i in range(rate * 5)]
        before = after = 0.0
        for n in range(len(far) // size):
            speaker = rtc.AudioFrame(bytearray(struct.pack(f"<{size}h", *far[n * size:(n + 1) * size])), rate, 1, size)
            apm.process_reverse_stream(speaker)
            echo = [far[n * size + k - delay] // 2 if n * size + k >= delay else 0 for k in range(size)]
            mic = rtc.AudioFrame(bytearray(struct.pack(f"<{size}h", *echo)), rate, 1, size)
            apm.process_stream(mic)
            if n > 250:
                before += liveaudio.level(struct.pack(f"<{size}h", *echo))
                after += liveaudio.level(bytes(mic.data.cast("B")))
        self.assertLess(after, before * 0.2)


if __name__ == "__main__":
    unittest.main()
