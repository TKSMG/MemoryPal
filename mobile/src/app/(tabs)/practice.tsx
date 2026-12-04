/**
 * Brain training: the half of the app for keeping memory sharp in general,
 * apart from any one subject. Short puzzles grouped by what they train, and
 * calm everyday-memory practice (people, routines, places). Study is the
 * other half, for learning your own material.
 */
import Ionicons from '@expo/vector-icons/Ionicons';
import { Href, router } from 'expo-router';

import { todayIso } from '../../core/dates';
import { PUZZLES, PuzzleKind, Skill, streakText, todaysPuzzles, puzzle as puzzleInfo } from '../../core/puzzles';
import { usePrefs, useStore } from '../../state/AppState';
import { Button, Card, HeroEyebrow, ListGroup, ListRow, Screen, Txt } from '../../ui/components';
import { useTheme } from '../../ui/theme';

const PUZZLE_ICONS: Record<PuzzleKind, keyof typeof Ionicons.glyphMap> = {
  sequence: 'keypad-outline', words: 'reader-outline', pairs: 'swap-horizontal-outline', missing: 'eye-off-outline',
  names: 'people-outline', places: 'home-outline', story: 'book-outline', routine: 'list-outline',
  sort: 'albums-outline', search: 'search-outline', nback: 'repeat-outline',
};

/** What each group of puzzles works on, in plain words. */
const SKILL_GROUPS: { skill: Skill; header: string; footer: string }[] = [
  { skill: 'memory', header: 'Short-term memory', footer: 'Holding a few things in mind at once, the way you keep a phone number until you dial it.' },
  { skill: 'everyday', header: 'Everyday memory', footer: 'Names, where things are and what you just read: the memory most people notice slipping first.' },
  { skill: 'attention', header: 'Attention', footer: 'Noticing and keeping track. Good attention is the first step of remembering anything.' },
  { skill: 'thinking', header: 'Thinking and order', footer: 'Putting things in groups and in order, which makes them easier to find again later.' },
];

export default function BrainTraining() {
  const theme = useTheme();
  const c = theme.colors;
  const store = useStore();
  const [prefs] = usePrefs();
  const everyday = ['everyday', 'caregiver'].includes(store.onboarding.persona) || store.accessibility.caregiver_mode;
  const mix = todaysPuzzles(prefs.puzzles, todayIso(), everyday);
  // People who came for everyday memory see those puzzles first.
  const groups = everyday ? [SKILL_GROUPS[1], SKILL_GROUPS[0], ...SKILL_GROUPS.slice(2)] : SKILL_GROUPS;
  const gentleDue = store.dueCards('Everyday Memory').length;

  return (
    <Screen title="Brain training">
      <Card tone="hero" style={{ gap: 12 }}>
        <HeroEyebrow dot>About 5 minutes</HeroEyebrow>
        <Txt variant="h2" color={c.heroInk}>Today’s puzzles</Txt>
        <Txt variant="muted" color={c.heroMuted}>{mix.map((kind) => puzzleInfo(kind).title).join(' · ')}</Txt>
        <Txt variant="small" color={c.heroMuted}>{streakText(prefs.puzzles, todayIso())}</Txt>
        <Button kind="hero" label="Start today’s puzzles" icon="play" onPress={() => router.push('/puzzle?daily=1' as Href)} />
      </Card>

      {groups.map((group) => (
        <ListGroup key={group.skill} header={group.header} footer={group.footer}>
          {PUZZLES.filter((item) => item.skill === group.skill).map((item) => {
            const saved = prefs.puzzles.kinds[item.kind];
            return (
              <ListRow
                key={item.kind}
                icon={PUZZLE_ICONS[item.kind]}
                title={item.title}
                detail={item.body}
                value={saved ? `Level ${saved.level}` : undefined}
                onPress={() => router.push(`/puzzle?kind=${item.kind}` as Href)}
              />
            );
          })}
        </ListGroup>
      ))}

      <ListGroup header="Remember your day" footer="Cards about the people, routines and places in your life, practiced gently at a calm pace. Good to set up together with family or a carer.">
        <ListRow icon="leaf-outline" title="Gentle review" detail="People, routines and places, a few at a time." value={gentleDue ? String(gentleDue) : undefined} onPress={() => router.push('/review?mode=gentle' as Href)} />
        <ListRow icon="people-outline" title="Add a memory card" detail="A person, routine, place or reminder, in plain words." onPress={() => router.push('/add?mode=everyday' as Href)} />
      </ListGroup>

      <ListGroup header="Why these help">
        {[
          ['Little and often', 'A few minutes most days does more than a long session once a week.'],
          ['Just hard enough', 'Each puzzle gets harder when you do well and easier when you miss, so it stays a stretch without being a strain.'],
          ['Strategies carry over', 'The tips under each puzzle, like grouping numbers or picturing a scene, work on real shopping lists and names too.'],
        ].map(([title, body]) => (
          <ListRow key={title} title={title} detail={body} />
        ))}
      </ListGroup>
    </Screen>
  );
}
