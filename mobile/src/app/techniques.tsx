/**
 * Memory techniques: turn a list (or a set's answers) into an acronym, a
 * story, a peg list, a memory palace, a chunk map or a link chain. Saved as
 * hooks, each card shows its line when it comes up for review, and the study
 * plan learns which kind of hook you remember best. After saving, the
 * repetition path drills the set with those hooks.
 */
import { Href, router, useLocalSearchParams } from 'expo-router';
import { useState } from 'react';
import { View } from 'react-native';

import { parseIdeas, TECHNIQUES } from '../core/techniques';
import { addTechniqueHooks, techniqueItems } from '../features/decks';
import { useStore } from '../state/AppState';
import { confirm, notify } from '../ui/feedback';
import { Button, Card, Field, Pills, Row, Screen, SpeakButton, Txt } from '../ui/components';
import { useTheme } from '../ui/theme';

export default function Techniques() {
  const theme = useTheme();
  const c = theme.colors;
  const store = useStore();
  const sets = store.decks();
  const [ideas, setIdeas] = useState('');
  // A set chosen here fills the box with its answers; its cards can then keep their lines as hooks.
  const [set, setSet] = useState('');
  const [technique, setTechnique] = useState(TECHNIQUES[0].key);
  // The set whose cards just got hooks, for the next step.
  const [hooked, setHooked] = useState('');
  const items = parseIdeas(ideas);
  const chosen = TECHNIQUES.find((item) => item.key === technique) ?? TECHNIQUES[0];
  const output = items.length ? chosen.make(items) : '';
  const fromSet = set ? techniqueItems(store, set) : null;
  const unchanged = !!fromSet && fromSet.items.join('\n') === ideas;

  // A study plan step opens this screen on one set with a technique chosen
  // (applied once per new link, while rendering, as React suggests for props).
  const params = useLocalSearchParams<{ technique?: string; deck?: string }>();
  const link = params.technique || params.deck ? `${params.technique ?? ''}\u0000${params.deck ?? ''}` : '';
  const [appliedLink, setAppliedLink] = useState('');
  if (link && link !== appliedLink) {
    setAppliedLink(link);
    if (params.technique && TECHNIQUES.some((item) => item.key === params.technique)) setTechnique(params.technique);
    if (params.deck && sets.includes(params.deck)) {
      setSet(params.deck);
      setIdeas(techniqueItems(store, params.deck).items.join('\n'));
    }
  }

  const chooseSet = (name: string) => {
    setSet(name);
    setHooked('');
    setIdeas(name ? techniqueItems(store, name).items.join('\n') : '');
  };
  const saveHooks = async () => {
    if (!fromSet) return;
    if (!(await confirm('Save as memory hooks?', `Each of the ${fromSet.cards.length} cards in ${set} gets its own line from the ${chosen.title.toLowerCase()}, added to its memory hook.`, 'Save hooks'))) return;
    const changed = addTechniqueHooks(store, set, technique);
    setHooked(set);
    if (!changed) notify('Nothing to add', 'Those cards already have these hooks.');
  };
  const due = hooked ? store.dueCards(hooked).length : 0;

  return (
    <Screen>
      <Txt variant="muted">
        {theme.plain(
          'Give each thing a picture, a place or a word to hang on. Save the lines on a set’s cards and they show up as hints when you review.',
          'Turn a list into something easy to picture. Save it on your cards to see it when you practice.',
        )}
      </Txt>
      <Card>
        {sets.length ? (
          <Pills label="Use a set’s cards, or your own list" value={set} onChange={chooseSet} options={[{ value: '', label: 'My own list' }, ...sets.map((name) => ({ value: name, label: name }))]} />
        ) : null}
        <Field
          label="Things to remember"
          hint="Separate them with commas or new lines."
          value={ideas}
          onChangeText={(text) => {
            setIdeas(text);
            setHooked('');
          }}
          multiline
          placeholder="milk, eggs, bread, apples"
        />
        <Pills label="Technique" value={technique} onChange={(value) => { setTechnique(value); setHooked(''); }} options={TECHNIQUES.map((item) => ({ value: item.key, label: item.title }))} />
        <Txt variant="muted">{chosen.blurb}</Txt>
        {output ? (
          <View style={{ backgroundColor: c.alt, borderRadius: 14, padding: 14, gap: 8 }} accessibilityLiveRegion="polite">
            <Txt variant="body">{output}</Txt>
            <Row style={{ justifyContent: 'flex-end' }}>
              <SpeakButton text={output} label="Read it aloud" />
            </Row>
          </View>
        ) : null}
        {output && unchanged && !hooked ? (
          <Button icon="bookmark-outline" label={`Save as hooks on ${set}’s cards`} onPress={saveHooks} hint="Each card gets its own line, added to its memory hook" />
        ) : null}
      </Card>

      {hooked ? (
        // Saving hooks leads on to practice instead of ending here: drill the
        // set in order with its hooks, then let the schedule take over.
        <Card tone="alt" style={{ gap: 10 }}>
          <Txt variant="h3" accessibilityRole="header">{`Hooks saved on ${hooked}`}</Txt>
          <Txt variant="muted">Next, say the set in order a few times with the repetition path. Each card shows its hook when you check the answers, and again when it comes up for review.</Txt>
          <Button kind="primary" icon="repeat-outline" label="Drill it with the repetition path" onPress={() => router.push(`/repetition?deck=${encodeURIComponent(hooked)}` as Href)} />
          {due ? <Button icon="play" label={`Review the ${due} due now`} onPress={() => router.push(`/review?mode=due&deck=${encodeURIComponent(hooked)}` as Href)} /> : null}
        </Card>
      ) : null}
    </Screen>
  );
}
