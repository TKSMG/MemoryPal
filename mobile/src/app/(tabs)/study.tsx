/**
 * Study: the half of the app for learning your own material, with what's
 * waiting in each way through it. Brain training (puzzles and everyday
 * memory) is the other half.
 */
import Ionicons from '@expo/vector-icons/Ionicons';
import { Href, router } from 'expo-router';
import { View } from 'react-native';

import { useStore } from '../../state/AppState';
import { Button, Card, HeroEyebrow, ListGroup, ListRow, Screen, Txt } from '../../ui/components';
import { useTheme } from '../../ui/theme';

export default function Study() {
  const store = useStore();
  const theme = useTheme();
  const c = theme.colors;
  const due = store.dueCards().length;
  const weak = store.weakCards().length;
  const fresh = store.cards.filter((card) => card.repetitions === 0 && card.lapses === 0).length;

  type Option = { icon: keyof typeof Ionicons.glyphMap; title: string; body: string; count?: number; href: Href };
  // The study half of the app, in the order the methods work together:
  // retrieve on a schedule, give hard things a hook and drill them, test
  // yourself in new ways, and let a plan put it all on the calendar.
  const groups: { header: string; footer?: string; options: Option[] }[] = [
    {
      header: 'Recall on schedule',
      footer: 'Answering from memory before you look builds recall far better than rereading. A miss still helps: the card simply comes back sooner.',
      options: [
        { icon: 'flash-outline', title: 'Quick 10', body: 'Due cards first, then shaky ones. About five minutes.', href: '/review?mode=quick' },
        { icon: 'fitness-outline', title: theme.plain('Weak cards', 'Cards to practice more'), body: 'Cards you have missed, found hard or not studied yet, hardest first.', count: weak, href: '/review?mode=weak' },
        { icon: 'sparkles-outline', title: 'New cards', body: 'Cards you haven’t studied yet, up to 20.', count: fresh, href: '/review?mode=new' },
      ],
    },
    {
      header: 'Make it stick',
      footer: 'Hooks you save show up on the cards when you review them, and your study plan learns which kind works best for you.',
      options: [
        { icon: 'bulb-outline', title: 'Memory techniques', body: 'Acronyms, stories, peg lists, memory palaces, chunk maps and link chains.', href: '/techniques' },
        { icon: 'repeat-outline', title: 'Repetition path', body: 'Recall a set in growing runs: 5, 5‑4, 5‑4‑3, then 3‑2‑1.', href: '/repetition' },
      ],
    },
    {
      header: 'Test yourself',
      options: [
        { icon: 'list-circle-outline', title: 'Quick quiz', body: 'Mixed questions: pick, match, fill in the blank, true or false.', href: '/quiz' },
        { icon: 'chatbubbles-outline', title: 'Talk-back study', body: 'Talk with the AI tutor, or hear each question read aloud and type the answer.', href: '/talkback?mode=quick' },
      ],
    },
    {
      header: 'Plan it',
      options: [{ icon: 'map-outline', title: 'Study plan', body: 'Your time and goal become steps for each day, using all of the above.', href: '/plan' }],
    },
  ];

  return (
    <Screen title="Study">
      <Card tone="hero" style={{ gap: 12 }}>
        <HeroEyebrow>Review</HeroEyebrow>
        <View style={{ gap: 4 }}>
          <Txt variant="h2" color={c.heroInk}>{due ? `${due} card${due === 1 ? '' : 's'} due` : 'Nothing due right now'}</Txt>
          <Txt variant="muted" color={c.heroMuted}>
            {theme.plain(
              'Answer from memory, then rate how it went. Easy cards come back later; hard ones sooner.',
              'Try to remember each answer, then say how it went.',
            )}
          </Txt>
        </View>
        <Button kind="hero" label={due ? 'Start review' : 'Practice anyway'} icon="play" onPress={() => router.push(due ? '/review?mode=due' : '/review?mode=quick')} />
      </Card>

      {groups.map((group) => (
        <ListGroup key={group.header} header={group.header} footer={group.footer}>
          {group.options.map((option) => (
            <ListRow
              key={option.title}
              icon={option.icon}
              title={option.title}
              detail={option.body}
              value={option.count !== undefined ? String(option.count) : undefined}
              onPress={() => router.push(option.href)}
              accessibilityLabel={`${option.title}. ${option.body}${option.count !== undefined ? ` ${option.count} cards.` : ''}`}
            />
          ))}
        </ListGroup>
      ))}

      <ListGroup header="Why these work">
        {[
          ['Spaced practice', 'Reviewing just as something starts to fade makes it last much longer than cramming.'],
          ['Retrieval practice', 'Trying to recall, especially when it is hard, is what builds memory.'],
          ['Elaboration', 'Ask why and how. Linking a fact to what you know gives it more hooks.'],
          ['Dual coding', 'Pair words with a picture or a sound for a second route back.'],
        ].map(([title, body]) => (
          <ListRow key={title} title={title} detail={body} />
        ))}
      </ListGroup>
    </Screen>
  );
}
