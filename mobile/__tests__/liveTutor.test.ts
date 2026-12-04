/** Live Talk-back: audio helpers and the Gemini Live conversation flow, with a fake socket and fake audio. */
import { base64Length, pcmMs, utf8 } from '../src/features/pcm';
import { cutOffNote, heardPart, liveAssessment, LiveAudio, LiveSocket, LiveTutor, NOT_ANSWERED, QUIET_LINE, QUIET_NUDGE_MS, spoken, TURN_MIN_MS } from '../src/features/liveTutor';
import type { Outcome, TalkCard } from '../src/features/talkback';
import { startLive } from '../src/cloud/ai';
import { amplify, boostDb, decodeBase64, encodeBase64, GATE, levelDb, silenceBase64, SpeechGate } from '../src/features/speechGate';

jest.mock('expo-constants', () => ({ __esModule: true, default: { expoConfig: { extra: { supabaseUrl: 'https://proj.supabase.co/', supabasePublishableKey: 'sb_publishable_x' } } } }));

const b64 = (bytes: number) => btoa(String.fromCharCode(...new Uint8Array(bytes)));

describe('audio helpers', () => {
  test('base64 length and play time', () => {
    for (let n = 0; n < 8; n++) expect(base64Length(b64(n))).toBe(n);
    expect(pcmMs(b64(4800), 24000)).toBe(100);
  });

  test('UTF-8 frames decode', () => {
    expect(utf8(new TextEncoder().encode('{"a":"café ✓"}'))).toBe('{"a":"café ✓"}');
  });
});

class FakeSocket implements LiveSocket {
  sent: Record<string, unknown>[] = [];
  closed = false;
  binaryType = '';
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null = null;
  constructor(public url: string) {}
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  close() {
    this.closed = true;
  }
  server(message: Record<string, unknown>, binary = false) {
    const text = JSON.stringify(message);
    this.onmessage?.({ data: binary ? new TextEncoder().encode(text).buffer : text });
  }
}

const APP_SETUP = { model: 'models/gemini-3.8-live', realtimeInputConfig: { automaticActivityDetection: { disabled: true } } };

function setup(minutes = 10, gate: SpeechGate | null = null, liveSetup: Record<string, unknown> = { model: 'models/gemini-3.8-live' }) {
  let now = 1_000_000;
  const played: string[] = [];
  let mic: ((data: string) => void) | null = null;
  const audio: LiveAudio & { muted: boolean; stopped: boolean; cleared: number } = {
    muted: false,
    stopped: false,
    cleared: 0,
    async start(onMic) {
      mic = onMic;
    },
    setMuted(muted) {
      this.muted = muted;
    },
    play(chunk) {
      played.push(chunk);
    },
    clear() {
      this.cleared += 1;
    },
    stop() {
      this.stopped = true;
    },
  };
  const cards: Record<string, TalkCard> = { c1: { id: 'a', front: 'Capital of France?', back: 'Paris' }, c2: { id: 'b', front: '2 + 2?', back: '4' } };
  const rated: [string, Outcome][] = [];
  let socket: FakeSocket | null = null;
  const tutor = new LiveTutor({
    token: 'auth_tokens/xyz',
    setup: liveSetup,
    cards,
    minutes,
    audio,
    openSocket: (url) => (socket = new FakeSocket(url)),
    onRate: (card, outcome) => rated.push([card.id, outcome]),
    now: () => now,
    gate,
  });
  tutor.start();
  const ws = socket as unknown as FakeSocket;
  return {
    tutor,
    ws,
    audio,
    played,
    rated,
    mic: (chunk: string) => mic?.(chunk),
    advance: (ms: number) => {
      now += ms;
      jest.advanceTimersByTime(ms);
    },
  };
}

const heard = (text: string) => ({ serverContent: { inputTranscription: { text } } });
const audioMessage = (ms: number) => ({ serverContent: { modelTurn: { parts: [{ inlineData: { data: b64(ms * 48), mimeType: 'audio/pcm;rate=24000' } }] } } });

describe('live tutor conversation', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  test('connects with the token, sends the set-up, then starts the tutor and the microphone', async () => {
    const { tutor, ws, mic } = setup();
    expect(ws.url).toContain('BidiGenerateContentConstrained?access_token=auth_tokens%2Fxyz');
    expect(ws.binaryType).toBe('arraybuffer');
    ws.onopen?.();
    expect(ws.sent[0]).toEqual({ setup: { model: 'models/gemini-3.8-live' } });
    expect(tutor.getSnapshot().phase).toBe('connecting');
    ws.server({ setupComplete: {} }, true);
    await Promise.resolve();
    expect(tutor.getSnapshot().phase).toBe('live');
    expect((ws.sent[1].clientContent as { turnComplete: boolean }).turnComplete).toBe(true);
    mic('AQIDBA==');
    expect(ws.sent[2]).toEqual({ realtimeInput: { audio: { data: 'AQIDBA==', mimeType: 'audio/pcm;rate=16000' } } });
  });

  test('speech plays as it arrives, and talking over the tutor clears it', () => {
    const { tutor, ws, played, audio, advance } = setup();
    ws.server({ setupComplete: {} });
    for (let i = 0; i < 10; i++) ws.server(audioMessage(100)); // one second of speech
    expect(played.length).toBe(10);
    expect(tutor.getSnapshot().speaking).toBe('tutor');
    advance(200);
    ws.server({ serverContent: { interrupted: true } });
    expect(audio.cleared).toBe(1);
    expect(tutor.getSnapshot().speaking).not.toBe('tutor');
  });

  test('captions follow each turn', () => {
    const { tutor, ws } = setup();
    ws.server({ setupComplete: {} });
    ws.server({ serverContent: { outputTranscription: { text: 'What is the capital ' } } });
    ws.server({ serverContent: { outputTranscription: { text: 'of France?' } } });
    ws.server({ serverContent: { turnComplete: true } });
    ws.server({ serverContent: { inputTranscription: { text: 'Paris' } } });
    expect(tutor.getSnapshot().tutorLine).toBe('What is the capital of France?');
    expect(tutor.getSnapshot().youLine).toBe('Paris');
    ws.server({ serverContent: { outputTranscription: { text: 'Yes! Next one.' } } });
    ws.server({ serverContent: { inputTranscription: { text: 'Four' } } });
    expect(tutor.getSnapshot().tutorLine).toBe('Yes! Next one.');
    expect(tutor.getSnapshot().youLine).toBe('Four');
  });

  test('record_answer rates each card once and always answers the tool call', () => {
    const { tutor, ws, rated } = setup();
    ws.server({ setupComplete: {} });
    ws.server(heard('Paris'));
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right', said: 'Paris' } }] } });
    ws.server(heard('No wait, Lyon'));
    ws.server({ toolCall: { functionCalls: [{ id: '2', name: 'record_answer', args: { card: 'c1', result: 'wrong' } }, { id: '3', name: 'record_answer', args: { card: 'c9', result: 'right' } }] } });
    ws.server(heard('skip'));
    ws.server({ toolCall: { functionCalls: [{ id: '4', name: 'record_answer', args: { card: 'c2', result: 'skipped' } }] } });
    expect(rated).toEqual([['a', 'right']]);
    const responses = ws.sent.filter((m) => m.toolResponse).flatMap((m) => (m.toolResponse as { functionResponses: { id: string; response: { result: string } }[] }).functionResponses);
    expect(responses.map((r) => [r.id, r.response.result])).toEqual([['1', 'saved'], ['2', 'saved'], ['3', 'error: unknown card key or result'], ['4', 'saved']]);
    expect(responses.map((r) => (r.response as { next?: string }).next)).toEqual(['c2', 'c2', undefined, 'none: every card is done, so give the summary']);
    expect(tutor.getSnapshot().results.map((r) => [r.card.id, r.outcome])).toEqual([['a', 'wrong'], ['b', 'skipped']]);
  });

  test('a card is only saved once the learner has said something, so silence never reuses the last answer', () => {
    const { tutor, ws, rated } = setup();
    ws.server({ setupComplete: {} });
    const reply = () => {
      const last = ws.sent.filter((m) => m.toolResponse).pop() as { toolResponse: { functionResponses: { response: { result: string; next?: string } }[] } };
      return last.toolResponse.functionResponses[0].response;
    };
    // Nothing said yet: the first card isn't saved.
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'wrong' } }] } });
    expect(reply()).toEqual({ result: NOT_ANSWERED, next: 'c1', scheduling: 'SILENT' });
    ws.server(heard('Paris'));
    ws.server({ toolCall: { functionCalls: [{ id: '2', name: 'record_answer', args: { card: 'c1', result: 'right', said: 'Paris' } }] } });
    expect(reply().result).toBe('saved');
    // The learner goes quiet; the tutor tries to judge the next card from the last answer.
    ws.server({ toolCall: { functionCalls: [{ id: '3', name: 'record_answer', args: { card: 'c2', result: 'wrong', said: 'Paris' } }] } });
    expect(reply()).toEqual({ result: NOT_ANSWERED, next: 'c2', scheduling: 'SILENT' });
    // A repeat for a saved card, with nothing new said, keeps the saved result.
    ws.server({ toolCall: { functionCalls: [{ id: '4', name: 'record_answer', args: { card: 'c1', result: 'wrong' } }] } });
    expect(reply()).toEqual({ result: 'already saved', next: 'c2', question: '2 + 2?', scheduling: 'SILENT' });
    // A sound with no words isn't an answer either.
    ws.server(heard(' … '));
    ws.server({ toolCall: { functionCalls: [{ id: '5', name: 'record_answer', args: { card: 'c2', result: 'wrong' } }] } });
    expect(reply().result).toBe(NOT_ANSWERED);
    ws.server(heard('four'));
    ws.server({ toolCall: { functionCalls: [{ id: '6', name: 'record_answer', args: { card: 'c2', result: 'right' } }] } });
    expect(rated).toEqual([['a', 'right'], ['b', 'right']]);
    expect(tutor.getSnapshot().results.map((r) => r.outcome)).toEqual(['right', 'right']);
  });

  test('a late transcript of the last answer does not count as an answer to the next card', async () => {
    const { ws, mic, rated } = setup(10, new SpeechGate());
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 40; i++) mic(tone(20, -60));
    for (let i = 0; i < 30; i++) mic(tone(20, -20));
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right' } }] } });
    expect(rated).toEqual([['a', 'right']]);
    // The words for that answer only now arrive; the learner then stays quiet.
    ws.server(heard('Paris'));
    for (let i = 0; i < 100; i++) mic(tone(20, -60));
    ws.server({ toolCall: { functionCalls: [{ id: '2', name: 'record_answer', args: { card: 'c2', result: 'wrong', said: 'Paris' } }] } });
    expect(rated).toEqual([['a', 'right']]);
  });

  test('cut off mid-question, the tutor is told how much the learner heard', () => {
    const { ws, advance } = setup();
    ws.server({ setupComplete: {} });
    const notes = () => ws.sent.filter((m) => m.clientContent && (m.clientContent as { turnComplete: boolean }).turnComplete === false);
    ws.server({ serverContent: { outputTranscription: { text: 'Next one: what is two plus two, do you think?' } } });
    for (let i = 0; i < 20; i++) ws.server(audioMessage(100)); // two seconds of speech
    advance(500);
    ws.server({ serverContent: { interrupted: true } });
    expect(notes()).toHaveLength(1);
    const note = notes()[0].clientContent as { turns: { parts: { text: string }[] }[] };
    expect(note.turns[0].parts[0].text).toBe(cutOffNote('Next one:'));
    // Nearly finished when the learner cut in: nothing to say.
    ws.server({ serverContent: { outputTranscription: { text: 'Right, well done.' } } });
    for (let i = 0; i < 10; i++) ws.server(audioMessage(100));
    advance(800);
    ws.server({ serverContent: { interrupted: true } });
    expect(notes()).toHaveLength(1);
  });

  test('cut-off wording', () => {
    expect(heardPart('a b c d', 0.5)).toBe('a b');
    expect(heardPart('a b c d', 0.1)).toBe('');
    expect(cutOffNote('')).toContain('heard none');
    expect(cutOffNote('What is')).toContain('only heard "What is…"');
  });

  test('clear speech the gate lets through counts as an answer before its transcript arrives', async () => {
    const { ws, mic, rated } = setup(10, new SpeechGate());
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 40; i++) mic(tone(20, -60));
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right' } }] } });
    expect(rated).toEqual([]);
    for (let i = 0; i < 30; i++) mic(tone(20, -20));
    ws.server({ toolCall: { functionCalls: [{ id: '2', name: 'record_answer', args: { card: 'c1', result: 'right' } }] } });
    expect(rated).toEqual([['a', 'right']]);
  });

  test("app turns send only the learner's speech, between activityStart and activityEnd", async () => {
    const { ws, mic } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    const from = ws.sent.length;
    for (let i = 0; i < 40; i++) mic(tone(20, -60));
    expect(ws.sent.slice(from)).toEqual([]); // room noise: nothing goes to the tutor
    for (let i = 0; i < 30; i++) mic(tone(20, -20));
    for (let i = 0; i < 110; i++) mic(tone(20, -60));
    const kinds = ws.sent.slice(from).map((m) => Object.keys(m.realtimeInput as object)[0]);
    expect(kinds[0]).toBe('activityStart');
    expect(kinds[kinds.length - 1]).toBe('activityEnd');
    expect(new Set(kinds.slice(1, -1))).toEqual(new Set(['audio']));
    expect(kinds.length).toBeGreaterThan(30); // the half second before the gate opened went too
    expect(kinds.filter((k) => k === 'activityStart').length).toBe(1);
  });

  test('app turns: echo while the tutor talks is not sent, and muting mid-answer ends the turn', async () => {
    const { ws, mic, tutor } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 20; i++) ws.server(audioMessage(100));
    const from = ws.sent.length;
    for (let i = 0; i < 20; i++) mic(tone(20, -30));
    expect(ws.sent.slice(from)).toEqual([]);
    const { ws: ws2, mic: mic2, tutor: tutor2 } = setup(10, new SpeechGate(), APP_SETUP);
    ws2.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 30; i++) mic2(tone(20, -20));
    tutor2.setMuted(true);
    expect(ws2.sent[ws2.sent.length - 1]).toEqual({ realtimeInput: { activityEnd: {} } });
    tutor.stop();
    tutor2.stop();
  });

  test('app turns: a pause to think does not hand the tutor half an answer', async () => {
    const { ws, mic } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    const from = ws.sent.length;
    const marks = () => ws.sent.slice(from).map((m) => Object.keys((m.realtimeInput as object) ?? {})[0]).filter((k) => k === 'activityStart' || k === 'activityEnd');
    for (let i = 0; i < 40; i++) mic(tone(20, -60));
    for (let i = 0; i < 30; i++) mic(tone(20, -20)); // "it's, um"
    for (let i = 0; i < 85; i++) mic(tone(20, -60)); // 1.7 s to think: the gate closes, the turn doesn't end
    expect(marks()).toEqual(['activityStart']);
    for (let i = 0; i < 30; i++) mic(tone(20, -20)); // "Paris"
    for (let i = 0; i < 110; i++) mic(tone(20, -60));
    expect(marks()).toEqual(['activityStart', 'activityEnd']);
  });

  test('app turns: a click or a breath is never a turn, so the tutor gets nothing to judge', async () => {
    const { ws, mic, rated } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 40; i++) mic(tone(20, -60));
    const from = ws.sent.length;
    // Just long enough to open the gate, then nothing.
    for (let i = 0; i < GATE.openMs / 20 + TURN_MIN_MS / 20 - 2; i++) mic(tone(20, -20));
    for (let i = 0; i < 120; i++) mic(tone(20, -60));
    expect(ws.sent.slice(from)).toEqual([]);
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right' } }] } });
    expect(rated).toEqual([]);
  });

  test('app turns: "okay" said after a save, before the next question, is not its answer', async () => {
    const { ws, mic, rated } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 40; i++) mic(tone(20, -60));
    for (let i = 0; i < 30; i++) mic(tone(20, -20)); // "Paris"
    for (let i = 0; i < 110; i++) mic(tone(20, -60));
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right' } }] } });
    expect(rated).toEqual([['a', 'right']]);
    // The learner says "okay" (a whole turn) before the tutor asks the next card.
    for (let i = 0; i < 40; i++) mic(tone(20, -20));
    for (let i = 0; i < 110; i++) mic(tone(20, -60));
    ws.server(audioMessage(1000)); // "What's 2 + 2?"
    ws.server({ serverContent: { turnComplete: true } });
    // The learner stays quiet and the tutor judges c2 from the old answer.
    ws.server({ toolCall: { functionCalls: [{ id: '2', name: 'record_answer', args: { card: 'c2', result: 'right', said: 'Paris' } }] } });
    expect(rated).toEqual([['a', 'right']]);
  });

  test('app turns: talking over the tutor stops its speech straight away', async () => {
    const { ws, mic, audio, advance } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 40; i++) mic(tone(20, -60));
    for (let i = 0; i < 30; i++) ws.server(audioMessage(100)); // three seconds of tutor
    advance(500);
    const from = ws.sent.length;
    for (let i = 0; i < 40; i++) mic(tone(20, -15));
    expect(ws.sent.slice(from).some((m) => (m.realtimeInput as { activityStart?: object } | undefined)?.activityStart)).toBe(true);
    expect(audio.cleared).toBe(1);
  });

  test('quiet speech is made louder before it goes to the tutor; normal speech is left alone', async () => {
    const { ws, mic } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 40; i++) mic(tone(20, -65));
    for (let i = 0; i < 200; i++) mic(tone(20, -42));
    const sent = ws.sent.map((m) => (m.realtimeInput as { audio?: { data: string } } | undefined)?.audio?.data).filter((d): d is string => !!d && !isSilence(d));
    expect(levelDb(decodeBase64(sent[sent.length - 1]))).toBeGreaterThan(-34);
    expect(amplify(tone(20, -20), boostDb(-20))).toBe(tone(20, -20));
  });

  test('a quiet learner gets one nudge; older set-ups get none', async () => {
    const { ws, mic, advance } = setup(10, new SpeechGate(), APP_SETUP);
    const nudges = () => ws.sent.filter((m) => (m.clientContent as { turns?: { parts: { text: string }[] }[] } | undefined)?.turns?.[0].parts[0].text === QUIET_LINE);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    advance(30000);
    expect(nudges()).toEqual([]); // the tutor hasn't spoken yet
    ws.server(audioMessage(2000));
    advance(2000 + QUIET_NUDGE_MS - 1000);
    expect(nudges()).toEqual([]);
    advance(1500);
    expect(nudges().length).toBe(1);
    advance(60000);
    expect(nudges().length).toBe(1);
    for (let i = 0; i < 30; i++) mic(tone(20, -20));
    for (let i = 0; i < 110; i++) mic(tone(20, -60));
    advance(QUIET_NUDGE_MS + 2000);
    expect(nudges().length).toBe(2);
    const old = setup(10, new SpeechGate());
    old.ws.server({ setupComplete: {} });
    await Promise.resolve();
    old.ws.server(audioMessage(1000));
    old.advance(60000);
    expect(old.ws.sent.some((m) => JSON.stringify(m).includes('gone quiet'))).toBe(false);
  });

  test("notes the tutor wasn't meant to say are kept off the caption", () => {
    const { ws, tutor } = setup();
    ws.server({ setupComplete: {} });
    ws.server({ serverContent: { outputTranscription: { text: 'What is 2 + 2?' } } });
    ws.server({ serverContent: { turnComplete: true } });
    ws.server({ serverContent: { outputTranscription: { text: '<!-- Silence, waiting ' } } });
    expect(tutor.getSnapshot().tutorLine).toBe('What is 2 + 2?');
    ws.server({ serverContent: { outputTranscription: { text: 'for learner --> Take your time.' } } });
    expect(tutor.getSnapshot().tutorLine).toBe('Take your time.');
    expect(spoken('Nice [laughs] one (pause) *smiles* <b>ok</b>')).toBe('Nice one ok');
  });

  test('the caption shows what the tutor understood, without markers', () => {
    const { ws, tutor } = setup();
    ws.server({ setupComplete: {} });
    ws.server(heard('the capital is {cont} pear is'));
    expect(tutor.getSnapshot().youLine).toBe('the capital is pear is');
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right', said: 'Paris' } }] } });
    expect(tutor.getSnapshot().youLine).toBe('Paris');
    ws.server(heard('four'));
    expect(tutor.getSnapshot().youLine).toBe('four');
  });

  test('an answer given before the last card was saved still counts', async () => {
    const { ws, mic, rated } = setup(10, new SpeechGate(), APP_SETUP);
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    for (let i = 0; i < 30; i++) mic(tone(20, -20));
    for (let i = 0; i < 110; i++) mic(tone(20, -60));
    // The tutor asked c2 along with its verdict on c1, then saved c1 and ended its turn.
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right' } }] } });
    ws.server({ serverContent: { turnComplete: true } });
    for (let i = 0; i < 30; i++) mic(tone(20, -20));
    for (let i = 0; i < 110; i++) mic(tone(20, -60));
    ws.server(audioMessage(1000)); // the verdict on c2
    ws.server({ toolCall: { functionCalls: [{ id: '2', name: 'record_answer', args: { card: 'c2', result: 'right' } }] } });
    expect(rated).toEqual([['a', 'right'], ['b', 'right']]);
  });

  test('speech before the next question starts is not its answer', () => {
    const { ws, rated } = setup();
    ws.server({ setupComplete: {} });
    ws.server(heard('Paris'));
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c1', result: 'right' } }] } });
    ws.server(heard('cool thanks'));
    ws.server(audioMessage(1000));
    ws.server({ toolCall: { functionCalls: [{ id: '2', name: 'record_answer', args: { card: 'c2', result: 'wrong' } }] } });
    expect(rated.length).toBe(1);
    ws.server(heard('four'));
    ws.server({ toolCall: { functionCalls: [{ id: '3', name: 'record_answer', args: { card: 'c2', result: 'right' } }] } });
    expect(rated).toEqual([['a', 'right'], ['b', 'right']]);
  });

  test('the greeting is asked for only once the microphone and player are up', async () => {
    let ready: () => void = () => undefined;
    const { ws, audio } = setup();
    audio.start = () => new Promise<void>((done) => (ready = done));
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    expect(ws.sent.some((m) => m.clientContent)).toBe(false);
    ready();
    await Promise.resolve();
    await Promise.resolve();
    expect(JSON.stringify(ws.sent.find((m) => m.clientContent))).toContain('Greet them');
  });

  test('the picture follows the tutor as its speech plays, not as it arrives', () => {
    const { tutor, ws, advance } = setup();
    ws.server({ setupComplete: {} });
    // 300 ms of silence, then 300 ms of loud speech, arriving all at once.
    const quiet = new Uint8Array(300 * 48);
    const loud = new Uint8Array(300 * 48);
    for (let i = 0; i < loud.length / 2; i++) {
      const v = Math.round(12000 * Math.sin(i / 3));
      const u = v < 0 ? v + 0x10000 : v;
      loud[2 * i] = u & 0xff;
      loud[2 * i + 1] = u >> 8;
    }
    const pcm = new Uint8Array([...quiet, ...loud]);
    let text = '';
    for (let i = 0; i < pcm.length; i++) text += String.fromCharCode(pcm[i]);
    ws.server({ serverContent: { modelTurn: { parts: [{ inlineData: { data: btoa(text) } }] } } });
    expect(tutor.voice()).toEqual({ who: 'tutor', level: 0 });
    advance(150);
    expect(tutor.voice().level).toBe(0);
    advance(300);
    expect(tutor.voice().who).toBe('tutor');
    expect(tutor.voice().level).toBeGreaterThan(0.5);
    advance(200);
    expect(tutor.voice()).toEqual({ who: null, level: 0 });
  });

  test('end_session lets the goodbye play, then hangs up', () => {
    const { tutor, ws, audio, advance } = setup();
    ws.server({ setupComplete: {} });
    ws.server(audioMessage(500));
    ws.server({ toolCall: { functionCalls: [{ id: '9', name: 'end_session', args: {} }] } });
    advance(300);
    expect(tutor.getSnapshot().phase).toBe('live');
    advance(1000);
    expect(tutor.getSnapshot().phase).toBe('done');
    expect(ws.closed && audio.stopped).toBe(true);
  });

  test('the last minute asks for a wrap-up, and time up ends it', () => {
    const { tutor, ws, advance } = setup(2);
    ws.server({ setupComplete: {} });
    advance(61_000);
    const wrap = ws.sent.find((m) => (m.clientContent as { turnComplete?: boolean } | undefined)?.turnComplete === false);
    expect(JSON.stringify(wrap)).toContain('one minute');
    advance(60_000);
    expect(tutor.getSnapshot().phase).toBe('done');
  });

  test('mute stops sending and tells the voice detector; a dropped line is an error with results kept', () => {
    const { tutor, ws, audio, mic, rated } = setup();
    ws.server({ setupComplete: {} });
    ws.server(heard('five'));
    ws.server({ toolCall: { functionCalls: [{ id: '1', name: 'record_answer', args: { card: 'c2', result: 'close' } }] } });
    tutor.setMuted(true);
    expect(audio.muted).toBe(true);
    expect(ws.sent[ws.sent.length - 1]).toEqual({ realtimeInput: { audioStreamEnd: true } });
    const count = ws.sent.length;
    mic('AQI=');
    expect(ws.sent.length).toBe(count);
    ws.onclose?.({ code: 1006 });
    expect(tutor.getSnapshot().phase).toBe('error');
    expect(tutor.getSnapshot().error).toContain('saved');
    expect(rated).toEqual([['b', 'close']]);
  });

  test('a refused start says the tutor is busy', () => {
    const { tutor, ws } = setup();
    ws.onclose?.({ code: 1008, reason: 'Quota exceeded' });
    expect(tutor.getSnapshot().error).toContain('busy');
  });

  test('verdicts map to schedule ratings', () => {
    expect(liveAssessment('right')?.quality).toBe(4);
    expect(liveAssessment('close')?.quality).toBe(3);
    expect(liveAssessment('wrong')?.quality).toBe(1);
    expect(liveAssessment('skipped')).toBeNull();
  });
});

describe('starting a live conversation', () => {
  test('sends keyed cards to the ai function and returns the token and set-up', async () => {
    let body: Record<string, unknown> = {};
    const fetcher = (async (_url: string, init: { body: string }) => {
      body = JSON.parse(init.body);
      return new Response(JSON.stringify({ ok: true, action: 'live', result: { token: 'auth_tokens/t', setup: { model: 'models/m' }, minutes: 10 }, remaining: 7 }), { status: 200 });
    }) as unknown as typeof fetch;
    const cards = Array.from({ length: 45 }, (_, i) => ({ front: ` Q${i} `, back: `A${i}` }));
    const started = await startLive('token', cards, 'Bio', { fetcher });
    expect([body.action, body.turns]).toEqual(['live', 'app']);
    expect((body.cards as { key: string; front: string }[]).length).toBe(40);
    expect((body.cards as { key: string; front: string }[])[0]).toEqual({ key: 'c1', front: 'Q0', back: 'A0' });
    expect(started).toEqual({ token: 'auth_tokens/t', setup: { model: 'models/m' }, minutes: 10, remaining: 7 });
  });

  test('a used-up allowance is reported as such', async () => {
    const fetcher = (async () => new Response(JSON.stringify({ ok: false, error: 'limit_reached' }), { status: 429 })) as unknown as typeof fetch;
    await expect(startLive('token', [{ front: 'Q', back: 'A' }], '', { fetcher })).rejects.toMatchObject({ code: 'limit_reached' });
  });
});

/** base64 16 kHz PCM: `ms` of a tone at `db` dBFS (or silence below -99). */
function tone(ms: number, db: number): string {
  const samples = Math.round((ms * 16000) / 1000);
  const bytes = new Uint8Array(samples * 2);
  const amp = db <= -99 ? 0 : Math.pow(10, db / 20) * 32767 * Math.SQRT2;
  for (let i = 0; i < samples; i++) {
    const v = Math.max(-32768, Math.min(32767, Math.round(amp * Math.sin((2 * Math.PI * 220 * i) / 16000))));
    const u = v < 0 ? v + 0x10000 : v;
    bytes[2 * i] = u & 0xff;
    bytes[2 * i + 1] = u >> 8;
  }
  let text = '';
  for (let i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
  return btoa(text);
}

const isSilence = (chunk: string) => decodeBase64(chunk).every((b) => b === 0);

describe('speech gate', () => {
  test('base64 helpers', () => {
    for (let n = 0; n < 9; n++) expect(encodeBase64(new Uint8Array(n).fill(200))).toBe(btoa(String.fromCharCode(...new Uint8Array(n).fill(200))));
    expect(Array.from(decodeBase64(amplify(encodeBase64(new Uint8Array([0x00, 0x40, 0x00, 0xc0])), 12)))).toEqual([0xff, 0x7f, 0x00, 0x80]); // clipped, not wrapped
    for (let n = 0; n < 9; n++) expect(decodeBase64(silenceBase64(n))).toEqual(new Uint8Array(n));
    expect(Array.from(decodeBase64(btoa('\x01\x02\xff')))).toEqual([1, 2, 255]);
    expect(Math.round(levelDb(decodeBase64(tone(100, -20))))).toBe(-20);
    expect(levelDb(new Uint8Array(0))).toBe(-100);
  });

  test('room noise and short sounds send silence of the same length', () => {
    const gate = new SpeechGate();
    for (let i = 0; i < 50; i++) {
      const chunk = tone(20, -58);
      const out = gate.process(chunk, false);
      expect(out).toHaveLength(1);
      expect(isSilence(out[0])).toBe(true);
      expect(decodeBase64(out[0]).length).toBe(decodeBase64(chunk).length);
    }
    // A click (two loud chunks) doesn't open it.
    expect(gate.process(tone(20, -20), false).every(isSilence)).toBe(true);
    expect(gate.process(tone(20, -20), false).every(isSilence)).toBe(true);
    for (let i = 0; i < 10; i++) gate.process(tone(20, -60), false);
    expect(gate.isOpen).toBe(false);
  });

  test('speech opens it with the half second before, then stays open through a pause', () => {
    const gate = new SpeechGate();
    for (let i = 0; i < 40; i++) gate.process(tone(20, -60), false);
    const speech = tone(20, -25);
    let out: string[] = [];
    for (let i = 0; i < 20 && !gate.isOpen; i++) out = gate.process(speech, false);
    expect(gate.isOpen).toBe(true);
    // The pre-roll (about half a second of what was heard) comes first, real audio, not silence.
    expect(out.length).toBeGreaterThan(GATE.prerollMs / 20 - 2);
    expect(out[out.length - 1]).toBe(speech);
    // A thinking pause shorter than hangMs keeps it open and sends the real sound.
    for (let ms = 0; ms < GATE.hangMs - 100; ms += 20) expect(gate.process(tone(20, -60), false)).toEqual([expect.any(String)]);
    expect(gate.isOpen).toBe(true);
    for (let ms = 0; ms < 200; ms += 20) gate.process(tone(20, -60), false);
    expect(gate.isOpen).toBe(false);
  });

  test('while the tutor talks, its echo and a cough are kept out but talking over it gets through', () => {
    const gate = new SpeechGate();
    for (let i = 0; i < 40; i++) gate.process(tone(20, -60), false);
    // Echo of the tutor: as loud as quiet speech, for a long time.
    for (let i = 0; i < 100; i++) expect(gate.process(tone(20, -38), true).every(isSilence)).toBe(true);
    // A cough: loud but short.
    for (let i = 0; i < 10; i++) gate.process(tone(20, -15), true);
    for (let i = 0; i < 10; i++) gate.process(tone(20, -60), true);
    expect(gate.isOpen).toBe(false);
    // Really talking over it opens the gate.
    for (let i = 0; i < 30 && !gate.isOpen; i++) gate.process(tone(20, -20), true);
    expect(gate.isOpen).toBe(true);
  });

  test('a short "mm" while the tutor talks does not cut it off', () => {
    const gate = new SpeechGate();
    for (let i = 0; i < 40; i++) gate.process(tone(20, -60), false);
    for (let i = 0; i < 20; i++) gate.process(tone(20, -20), true); // 400 ms
    for (let i = 0; i < 20; i++) gate.process(tone(20, -60), true);
    expect(gate.isOpen).toBe(false);
  });

  test('talking softly for a long time does not raise the bar until quieter words are lost', () => {
    const gate = new SpeechGate();
    for (let i = 0; i < 40; i++) gate.process(tone(20, -62), false);
    // Ten seconds of soft sounds just under the bar (trailing syllables, a quiet voice).
    for (let i = 0; i < 500; i++) gate.process(tone(20, -51), false);
    expect(gate.noiseDb).toBeLessThan(-55);
    for (let i = 0; i < 20 && !gate.isOpen; i++) gate.process(tone(20, -45), false);
    expect(gate.isOpen).toBe(true);
  });

  test('the tutor sends gated audio and stops the gate when muted', async () => {
    const { tutor, ws, mic } = setup(10, new SpeechGate());
    ws.onopen?.();
    ws.server({ setupComplete: {} });
    await Promise.resolve();
    const before = ws.sent.length;
    mic(tone(20, -60));
    const sent = ws.sent.slice(before) as { realtimeInput: { audio: { data: string; mimeType: string } } }[];
    expect(sent).toHaveLength(1);
    expect(isSilence(sent[0].realtimeInput.audio.data)).toBe(true);
    expect(sent[0].realtimeInput.audio.mimeType).toBe('audio/pcm;rate=16000');
    for (let i = 0; i < 20; i++) mic(tone(20, -20));
    const last = ws.sent[ws.sent.length - 1] as { realtimeInput: { audio: { data: string } } };
    expect(isSilence(last.realtimeInput.audio.data)).toBe(false);
    tutor.setMuted(true);
    const muted = ws.sent.length;
    mic(tone(20, -20));
    expect(ws.sent.length).toBe(muted);
    tutor.stop();
  });
});
