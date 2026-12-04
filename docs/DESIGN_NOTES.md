# MemoryPal Design Notes

I want MemoryPal to feel like a calm study app, not a giant school form.

The current direction is based on a few patterns that good learning apps tend to share:

- Start with a clear daily action.
- Keep sessions short enough to begin without overthinking.
- Show progress, streaks, and due work without making the app stressful.
- Use a focused testing screen when the learner is answering.
- Keep audio, notes, images, and other cues close to the task.
- Keep navigation steady; use focus mode or fullscreen when the user needs more room.
- Ask who the app is for on first launch, then show only the pages that person needs first.
- Make mistakes easy to recover from with undo, skip, and repeat options.
- Keep dialogs visually consistent with the app so profile names, recording prompts, warnings, and confirmations do not feel like a separate older program.

## Main UX Goals

The app should always answer three questions quickly:

- What should I study now?
- What am I trying to remember?
- What happens after I answer?

For testing builds, the app should also answer one project question quickly:

- What felt helpful, confusing, broken, or hard to use?

## Desktop Feel

The desktop app should stay fast and lightweight, but it should not feel unfinished. The visual style uses soft dark and light themes, clear cards, hover hints, a fixed tab bar across the top, and quiet page reveals.

No decoration for its own sake: it should look intentional and easy to trust.

Dialogs should feel like part of the app. Stock system prompts are still useful for file picking, but app decisions such as profile names, reset confirmation, recording length, and error messages should use MemoryPal's own modal style.

Page changes keep the old page on screen until the next one is ready, then show it in one repaint. Fast feedback still matters (the tab and title change at once), but the transition should not flash, slide, or pull attention away from the study task.

Custom Canvas shapes should use antialiased image drawing when Pillow is available. The app should still run without Pillow, but polished builds should install the image-preview extra so rounded titlebar and navigation controls look softer.

The app can reuse the feeling of the startup fade after layout changes without fading the whole app window. Build the new state first, then fade away a temporary same-color overlay so the background shell stays solid.

The logo is a lowercase "m" drawn as one unbroken white line of two arches (one idea leading to the next), with a single amber dot at the top right for the idea you just recalled. It sits on a flat pine-green tile (blue until v96) with only a gentle top-to-bottom shade. The earlier blue-to-violet gradient, sparkle and bead-like nodes were dropped in v70: sparkles and glossy purple gradients are what generic AI-made apps look like, and the beads blurred at small sizes. Keep it flat: no shadows, glows, sparkles or extra colours. The mark is simple enough to need no special small-size version; it stays crisp at 16px.

The navigation mark should use the generated MemoryPal logo as the standard product mark. A plain letter should only appear as an emergency fallback if the logo renderer fails.

The titlebar and navigation should use the same mark so the app feels like one product instead of a mix of sketches.

Checked-in icon exports should stay in `assets/` so the project has a reusable `.ico`, PNG preview, and scalable SVG even before a packaged release exists.

Wide builder pages need horizontal scrolling when they use side-by-side panels. Keeping the page reachable is more important than forcing every panel to squeeze into a narrow viewport.

Custom resize grips should apply the final size on release. This avoids constant redraw jitter and gives the fade a single settled state to reveal.

Feedback capture should stay local, short, and easy to export. Sending is always the tester's choice: one button sends directly, with email and a saved file as fallbacks, and the report says plainly what it includes. It never includes profile names or study cards. Testers should not need an account just to say that something was confusing, too small, broken, or useful.

Legacy data migration should copy old files forward without overwriting newer app-data changes. Long testing periods make data trust part of the user experience.

Data trust also covers damaged files and two open windows:

- Every save keeps the previous file as `memorypal-data.json.bak`.
- A damaged data file is copied aside and the last good save is loaded. Before v70, a damaged file loaded as an empty profile, and the next save wrote over it.
- A card deleted in one window stays deleted, even when another window saved in the meantime.
- Two profile names that would share a data folder ("My Profile" and "my-profile") are refused, because deleting one would have deleted the other's cards.

## One look on phone and PC (2026-11-25)

The phone is the reference; the desktop follows it element by element.

- Edges: `PAGE_GUTTER` (32) is the one left and right edge of the window. The tab bar's logo, the page title, every card and section heading start on it; Feedback, the header icons and the cards' right edges end on it. The 8px gap and 8px scrollbar on the right of each page sit inside the gutter, and the header starts `TITLE_BEARING` px left so the title's first letter, not its box, lines up. `tools/render_check/alignment_audit.py` measures this on every page.
- Corners: cards and groups round at 16 (phone `radiusLarge`); controls at 12. Panels with less than 14px padding keep 12 so corners stay clear of their contents.
- Lists: a row's count or state on the right is quiet muted text, as on the phone, not accent-coloured.
- Hero: the title is bold, the line under it is body size, and the button has body-size words with more room.
- Charts and meters: bars and progress tracks have round ends (`rounded_bar`), like the phone's.

## Palette and lists (v96)

Until v96 the colours were the stock set most generated apps share: a bright blue accent, violet as the second colour, and navy-slate dark surfaces. Together with grids of identical icon cards, that is the look people now read as "made by AI". v96 replaces both:

- Light mode is warm paper (`#f4f2ed`) and near-black ink, not cool blue-white. Dark mode is neutral graphite (`#141413`), not navy.
- One accent, pine green (`#146b5a` light, `#63c9ae` dark), used for the main action, the current tab, links and live counts. The logo's amber is the only warm colour, kept for streaks and badges. Violet is now a muted plum.
- Rating colours keep their meaning (red again, amber hard, green good, blue easy) at lower saturation.
- The desktop and phone palettes are the same values (`constants.py` and `mobile/src/ui/theme.ts`), and both still meet WCAG AA.
- Pages that lead to other pages (Study, Create, Practice, Today's study modes) are lists in one rounded panel: a line icon, the name, one line about it, a live count when there is one, and a chevron. The whole row is the target, and Tab, Enter and Space work on it. Don't go back to rows of same-size cards, each with an Open button.
- Use the app's line icons, not emoji, next to the app's own text. Emoji stay only in the badge gallery for now.
- Dropdowns use a line chevron, not clam's filled triangle. Quiz answers are left-aligned rows.

## Hero, tones and set colours (v100)

The v96 palette kept one accent everywhere, which read as monotonous: every
icon and every set the same green. v100 adds colour without leaving the theme:

- **Hero panel**: the main action of Today and Study sits on the logo's pine
  tile with the logo's amber dot before a short line ("Good evening",
  "Review"). Buttons on it are paper-on-pine (`Hero.TButton` / `kind="hero"`)
  and a lighter pine for the second action. Colours: `hero*` and `dot` in
  constants.py and theme.ts; every text pair is AA.
- **Tones**: pine, amber, clay, plum, slate, teal, moss, rose, all taken from
  the palette's existing text colours. Each page or study mode keeps one tone
  (desktop `ICON_TONES` by page key, phone `ICON_TONES` by Ionicon), shown as
  a soft tile behind its line icon in lists. Keep the two maps in step.
- **Sets** get a tone from their name (`set_tone` / `setTone`, same hash on
  both apps), used on the set's tile and its mastery bar. Main buttons stay
  pine, so the tones never compete with what to press.

## Design System (v70)

These rules came out of a full review against Khan Academy, Duolingo and NeuroNation. All three feel professional for the same reasons: one clear next action, a consistent set of controls, real type hierarchy, and colour used only to mean something.

Colour and contrast:

- Every text/background pair meets WCAG AA (4.5:1). That includes white text on primary, green, danger and violet in light mode, and those colours used as text on cards.
- Filled controls never hard-code white text. `on_color(fill)` picks white or dark ink, whichever reads better. Bright dark-mode accents such as the pine `#63c9ae` get dark text, because white on them is only 2:1.
- Colours are tokens in `constants.py` (`primary`, `rail_active`, `rail_text`, `rail_muted`, `focus`, `on_light`, ...). Don't use hex literals in views.
- A secondary button that would vanish into a tinted card is lifted to the card colour automatically.

Type: the scale mirrors the phone's (`mobile/src/ui/components.tsx` SIZES) at about 0.7pt per phone point, before the text-size multiplier: page title 25 bold (phone 34/700), card and hero headings 18-22 bold (h2 22/700), section headings 15-16 semibold (20/600), row titles 13 (17), body 12 (17), muted lines 11 (15), small labels 10 (13). Bold comes from `self.font("Segoe UI Bold", size)`; Semibold stays for the smaller headings, as on the phone. Do not set a global `*Font` option. It gives every ttk widget its own font, which overrides the style font, and until v70 it flattened every title and heading to body size. Fonts go on styles, or on classic Tk widget classes only.

Controls: buttons, dropdowns, choice pills and text fields are rounded 9-slice image elements (`install_rounded_controls`).

- Their corners take the colour of the surface they sit on, applied when the control is mapped.
- Text fields always show an edge. A white field on a white card with no border gives no hint of where to type.
- Use `row_button`, `solid_button` or a ttk style. Avoid new classic `tk.Button`s, which can't share the look.

Focus: keyboard focus is always visible as a solid amber rounded ring (WCAG 2.4.7). It is not an opt-in setting. The setting and high contrast only make the ring thicker. On buttons, the ring shows when focus arrives from the keyboard (Tab or the arrow keys) and clears once the mouse is used again, like a Mac or a browser's `:focus-visible`; otherwise it stayed on whatever was last clicked and read as a stuck selection. Text fields keep their ring always, because it shows where typing will go.

Text selection works like a web page or Word. Any label's words can be highlighted with the mouse (`install_text_selection` lays a read-only text box over the label), and a drag that leaves the label carries on into the labels above or below it in screen order, so moving the pointer down only ever adds to the highlight; Ctrl/Cmd+C copies it, one label per line. Typing boxes hide their blinking cursor while text is highlighted (`install_caret_hiding`; ttk entries use the `user2` state) and show it again after the next click or key. `tools/render_check/selection_probe.py` drags with the real mouse (Windows, or Xvfb with python-xlib) and checks all of this; the Scroll probe workflow runs it on Windows with "selection" ticked.

Tab bar (v77):

- The five destinations sit in a tab bar across the top of the window, the same as the phone's tabs: Today, Study, Create, Brain training and Progress. The logo is on the left and Feedback on the right; Settings stays in each page's header. This replaced the side rail, so pages get the full window width.
- On a narrow window the brand name hides first, then the tab labels, leaving icons with tooltips, so the tabs never overlap.
- The active destination is a soft tinted pill in the accent colour, not a bright block. Pages inside a destination (Review inside Study, Puzzles inside Brain training) light up their destination.
- The line above each page title names the destination it belongs to.
- Every tab has a line icon (`LINE_ICONS`, drawn on a 24-unit grid with one stroke weight, like SF Symbols) and tabs are at least 36px tall. Icons are drawn in code, so there is no image file to ship and they follow the theme colours.
- Icon sizes (v78): tab icons 20px beside 13pt labels; header buttons draw line icons at about half their 42px size (not icon-font glyphs, whose fallbacks off Windows were tiny); hub-tile icons 24px in a 40px badge. On the phone, content icons use `theme.icon(size)` so they grow with the in-app text size; the tab bar stays fixed like its labels.
- Hub tiles carry the same icons in a tinted square. When a hub has four or fewer tiles, the rows share the visible height (up to a cap) so the tiles fill the page instead of leaving an empty band below.

Destructive actions: never put them next to everyday actions. Reset all data lives in Settings. Delete card lives inside the card editor, behind a confirmation. Import shows how many cards a backup has and keeps a copy of the current data before replacing it.

### Five destinations (v72)

The rail used to hold 17 pages. Duolingo has 5 tabs and Khan Academy about 4, and scanning 17 labels was slow, especially for older users. The pages are now grouped into five destinations (`HUBS` and `HUB_PAGES` in `MemoryPalDesktop.py`):

- **Today**: Dashboard, which also leads to the Study Plan.
- **Study**: what's due and one Start review button, then four groups in the order the methods work together: Recall on schedule (Quick 10, Weak cards, New cards), Make it stick (Memory techniques, Repetition path), Test yourself (Quick quiz, Talk-back) and Plan it (Study plan).
- **Create**: New set, Paste notes and Make with AI, then Sets and Library.
- **Brain training** (Train on the phone; the hub's key is still `practice`): Today's puzzles, every puzzle grouped by what it trains, puzzles from a set, and Remember your day (Everyday Memory, Gentle review). Everyday-memory puzzles come first for the everyday and caregiver personas.

Since v110 the app reads as two halves: Study is for learning your own material, Brain training keeps memory sharp apart from any subject. Anything that works on a person's own cards and feeds the schedule belongs in Study; general puzzles and everyday practice belong in Brain training. Study methods should hand on to the next one (save hooks, drill them, review them) instead of ending on a toast.
- **Progress**: Stats.

Every page stays reachable through Ctrl+K and Back.

### One page per job (v97)

The desktop had 22 pages behind those five tabs, about a third of them repeating each other, while the phone did the same work with about 12 screens. The desktop now matches the phone:

- Focus and Test Lab were Review under other names. Review is now one page that runs in modes (due, Quick 10, weak, new, gentle), as on the phone. Each mode takes its card list when it starts.
- Repetition Path kept its items only in a page draft, never as cards, so they didn't sync or get scheduled. It was removed in v97, then brought back in v109 (Kirthik: it was an important part of the app) as Practice > Repetition path on both apps (Study > Repetition path since v110), drilling a set's cards, the weakest cards or a typed list. Rounds are practice only and never reschedule cards.
- Cue Lab moved into Edit card: hint ideas go into the memory hook, and Picture, Sound and Video menus attach media to that card.
- Memory Gym only linked to pages one click away, so it went.
- Feedback is a dialog over the page it is about, not a page of its own.
- Settings → Page order went: with five fixed tabs it only shuffled tiles.

Don't add a page for something that can be a mode of an existing page or a section of a dialog.

## Platform Conventions

Each build should feel native where it runs, checked against Apple's Human Interface Guidelines (audit of 2026-10-11):

- **Mac:** a real menu bar (About, Settings… ⌘,, Edit, View, Go, Window, Help). Shortcuts use Command, and on-screen hints are written the Mac way (⌘K, ⌘Z, ⌘[ for Back). Text uses the system font instead of Segoe UI. Dialogs keep the native frame, so close is top-left. Tk only displays menu shortcuts, so every shortcut shown in a menu must also be bound.
- **Windows:** the system title bar and frame, coloured to match the theme (Windows 11 takes exact colours), on the main window and dialogs. Shortcuts are written Ctrl+K.
- **iPhone and iPad:** screens stop growing at a 720pt reading width and centre, so iPad lines stay readable. Sheets have Cancel or Done in the bar. Text follows Apple's styles (Large Title 34, Title 2 22, Headline 17 semibold, Body 17, Footnote 13), with sentence-case labels rather than spaced capitals. Buttons and cards shrink slightly the moment they're pressed.
- **Reduce motion** means a cross-fade, not no transition: people still see that the screen changed.

## Navigation And Motion

People should never feel lost: every page is reachable from the tab bar, from Ctrl+K, and by going Back. Big changes (theme, text size, rebuilding the shell) happen out of sight and appear in one frame; popups appear already finished instead of fading.

Resizing shows an outline of the new size while dragging and applies it once on release, the same way Windows does, so the page never reflows repeatedly. Small in-page updates use the same snapshot swap as page changes.

### Rendering Rules (v70)

Tk on Windows paints each widget separately and later than it is moved or created, which shows up as tearing and as elements flashing in. These rules keep every change appearing as one finished frame:

- **Page switches keep the old page up until the new one is ready** (`show_view`). The tab and title switch straight away, so every click answers at once; the new page is built out of sight under `run_hidden_change` (painting paused with `set_redraw_frozen`) and the window repaints once, finished. A placeholder skeleton used to go up first, but on pages that build in 50-400ms it read as a grey flash on every click.
- **Control artwork is made ahead of time.** The rounded tiles for buttons, menus and fields on each card colour are worked out while the app is idle after starting (`warm_corner_styles`), one style per timer tick, instead of on the first visit to a page.
- **Short scroll steps don't use a snapshot; big jumps do** (`ScrollFrame._present`). A wheel or touchpad step moves the page a few pixels: Windows blits what's already drawn and only a thin strip is painted fresh, which finishes well inside a frame. Copying the window into a snapshot and waiting for it to be composed took about 16ms a step and held scrolling to half the screen's rate (measured on Windows: 30 steps a second before, 64 after on a 64Hz screen, with 0-2 partly drawn frames in 50). Moves longer than a third of the page (Page Up/Down, Home/End, a big scrollbar jump) still go under one snapshot that comes down 90ms after scrolling stops.
- **Snapshots copy the app's own window, not the screen.** In-page updates and scroll steps pass `source=` to `show_screen_cover`, which copies from the window's device context (about 1ms, from memory) instead of reading back the whole composed screen (10-50ms). Because that copy can't include other windows, the snapshot is slotted into the z-order directly above the app, under any dialog, tooltip or other program already above it. Resizing still copies the screen, since the window grows past its old area.
- **Scrolling runs on the screen's refresh** (`ScrollFrame._scroll_step`). Each step starts just after a refresh (`ms_to_next_vblank`, from Windows' composition timing), so a steady scroll moves exactly once per frame; plain timers drifted against the refresh and every so often showed two steps in one frame and none in the next. A page that takes about a whole frame to draw steps straight away instead of waiting for the next refresh, which would halve its rate. The rate is read per scroll (`display_refresh_hz`: Windows, and `NSScreen.maximumFramesPerSecond` on a Mac, so ProMotion gets 120). While scrolling, Windows is asked for 1ms timers (`set_fine_timers`).
- **Touchpads follow the fingers 1:1; wheels glide.** A precision touchpad (deltas that aren't whole 120-unit notches, and any notch within 0.4s of one) and a Mac trackpad are already eased and coasted by the operating system, so their deltas are summed per frame and applied as they are (`_direct_scroll`); easing them again made the page trail the fingers. A mouse wheel notch moves a target that the page eases toward over about 130ms, so a fast spin becomes one continuous glide. Fingers on the pad take over from a wheel glide, and a scrollbar drag, Page Up/Down, Home or End takes over from both. With Reduce motion on, wheel notches jump straight there.
- **Page-sized containers are classic Tk frames, not ttk.** A ttk widget redraws by painting its whole size into an off-screen bitmap and copying all of it back, for any exposed strip, however thin. The scrolling content frame is as tall as the page, so every scroll step built and copied a page-sized bitmap: the cost grew with page length (about 5ms a step on a 2700px page in the cloud test, 50ms at 8000px, against under 2ms for a classic frame at any length), which is what made Progress and Library choppy on large, high-DPI screens. `ScrollFrame.inner`, `page_frame()` and `card()` are `tk.Frame`s (cards get their rounded corners from four small corner pictures, `round_tk_panel`); keep tall containers that way and don't wrap a page in a ttk frame. Layout still grows with the number of widgets, so long lists still show a page at a time: Library builds 20 cards per "Show more", and Focus lists 12 due cards with a count of the rest.
- **Pages stay alive between visits, like tabs.** A page built only from saved data (Today, the Study/Create/Practice hubs, Progress, Library, Sets, Plan, Focus, Training, Games: `KEEP_ALIVE_PAGES`) is hidden instead of destroyed when you leave it, and shown again as it was, scroll position included, on the next visit (about 10-15ms instead of 40-180ms). `page_state_key` lists everything such a page depends on: the store's `revision` (it goes up on every save and synced change), the day, the time of day, theme, text size, set filter and tour. When any of these changed, the page is rebuilt instead. A page with a session in progress (Review, Testing, Quiz, Capture, Settings...) always starts fresh, and opening the page you're already on rebuilds it. Theme and text-size changes drop every kept page.
- **The rail's pages are built ahead of time while the app is idle** (`prebuild_next_page`), the way tab apps load their tabs in the background. One page is built at a time, and only after a second with no key, click or pointer movement, so a click never waits behind it. The page is built under the visible one and then hidden, so nothing on screen changes.
- **Drawn artwork is kept, not redrawn.** Line icons are drawn in Python (16 samples a pixel, but only on edges: a pixel well inside or outside every stroke is filled or skipped from its centre alone) and saved in `icon-cache.bin` in the data folder (`memorypal/iconcache.py`), keyed by the icon shapes, so later starts and first page visits skip drawing them. Change the stroke or samples in `icon_cache_key` along with `icon_coverage`.
- **No list-in-list lookups over all cards.** `card in some_list` compares every field of every card; with a few hundred cards that made Focus take 0.3s to open. Compare by `id(card)` in a set. The quiz remembers each card text's cleaned form for the round (`questions._distractor_facts`, `_cloze_words`).
- **Snapshots are click-through** (`WS_EX_TRANSPARENT`), so a click or drag during the swap still reaches the app.
- **Images drawn in widgets must be opaque.** Tk on Windows draws a transparent image by reading the screen back on every redraw; with rounded buttons that took startup from about 1s to 14s and made pages paint piece by piece. Rounded tiles are baked onto the colour of the surface they sit on, with a separate set per surface.
- **Large 9-slice tiles.** ttk repeats an image element's middle rather than stretching it, so tiles are built large (in C, with Tk's photo copy) and the element is given a small minimum size.

How to check scrolling: run the **Scroll probe** workflow (Actions, Run workflow) or `python tools/render_check/scroll_probe.py library stats` on Windows or a Mac. It feeds a page touchpad deltas and wheel notches and prints steps per second, the gap between steps, hitches (gaps over 1.5 frames), and on Windows how many recorded frames weren't a clean picture of the page at one offset.

How to check: run `python tools\render_check\render_probe.py <outdir>` on Windows. It records the window at screen rate while it switches pages, scrolls, goes fullscreen, resizes, and changes theme and text size. For each scenario it reports how many distinct pictures appeared, any white flash, and any "mixed" frame that is neither the before nor the after state; mixed frames are saved as PNGs. A clean result is `changes=1 mixed_frames=0` for every scenario except scrolling. For scrolling, every saved frame should be a whole, fully drawn page.

How to check speed: `python tools/render_check/speed_probe.py` (also part of the Scroll probe workflow) prints start time with and without saved icons, each page's first and later open time with 300 cards, and a quiz round's build time.

Speed budget (150 cards): startup about 1.5s, most page switches under 0.25s, Library and Stats under 0.4s. A wheel step on the Dashboard about 20ms, on Library about 35ms.

## Dashboard And Progress

The Dashboard should answer "what do I do now?" with today's plan steps first, then quick study modes chosen for the person's persona. Progress (streaks, levels, badges, charts) should encourage without pressure: badges show how close the next one is, and charts explain what they mean in plain words.

## Fewer things at once (v102)

A design-taste review on 2026-11-08 found the phone near finished and the desktop showing too much at once. v102 removes rather than adds:

- Progress uses the one accent. The goal ring, "Goal reached", level and mastery bars are pine, not a second green or plum. Set tones stay on the set's icon only; its bar is pine.
- The amber dot from the logo appears once, on Today's greeting. Other hero panels have plain eyebrows.
- The desktop header is back, search, a "more" menu (tour, light or dark, backup), settings and the account. The streak and today's count are no longer repeated under every page title; only the sync status stays.
- Desktop Review works like the phone: the question, an optional typed answer and one Show answer button. The answer, Smart Check's suggestion (marked with a tick) and the four ratings come after. Skip and Back are text links.
- Quiz answers and matching are outlined rows on the field colour, not grey bars, which read as disabled. Their edge and text-field edges use `field_line`, 3:1 against the card (WCAG 1.4.11).
- One main button per page: Sets keeps New set green and the per-set Study buttons are secondary; Create's buttons are sized to their words.
- No helper lines under headings ("Picked for studying", "Ctrl+K jumps to any page"). The page finder and tooltips carry that.
- Header icons take keyboard focus with a visible ring; Enter and Space press them.

The same rules were then applied to the other pages:

- Progress card maturity is one pine ramp from light (new) to full (mature), on desktop and phone, because maturity is an order, not four kinds.
- Puzzles: no intro line, sentence-case titles and buttons, no green start buttons competing on one page. Each card has one line that says what to do, which the digits or words then replace. The large digit style is ink, not pine.
- Everyday Memory: no hero repeating the page title. It opens on today's date, the cards to review and one green Start gentle review. The builder has one Add card button (the kind dropdown already picks Person, Routine, Place or Reminder). Tips are plain text, not icon tiles.
- Library searches as you type (no Apply button). Backup buttons live in Settings and the More menu only. Each card's Edit is a text link.
- Memory techniques shows its result box only once there is a result, and the plan under the button once it is built.
- Text boxes with a label (`answer_area`) sit straight on their card with a field label, not inside a grey panel.

## First Run And Onboarding

A new profile should not open on a page full of tools. The Welcome screen asks one plain question (who is using MemoryPal?) and uses the answer to set Today's study modes, text size, and calmer defaults. Every choice stays editable in Settings, and choosing again resets only the settings the persona controls.

Existing profiles skip the Welcome screen. People already using the app should never be interrupted by setup they did not ask for.

The tour should be short (five or six steps), describe what the person will do on each page rather than listing every button, and always offer an End Tour exit.

## Read Aloud And Pace

Read aloud should work without extra downloads or internet access, so it uses the voice already built into the operating system. Card text goes through standard input, never the command line, so unusual text cannot break the command.

More time is a pace setting, not a separate mode: it stretches timed displays and slows the voice while leaving every other page the same.

## Memory Technique Output

Each idea needs its own hook. When a peg list, memory palace, or story runs past its built-in list, it continues with a clearly different twist (golden, frozen, garden, garage) instead of reusing a peg or place, because two ideas sharing one hook interfere with each other.

## Accounts And Sync

Accounts are optional and never block studying: the apps work fully offline, and sync runs quietly in the background (20 s after a change on the desktop, 15 s on the phone, on launch, and every 10 minutes).

- **Merging, not overwriting.** Each card, capture, settings group and day of activity is its own sync record. Both apps keep the last synced copy and merge field by field; the review schedule moves as one group and the side with more progress wins. An edit beats a delete, so nothing studied is lost.
- **Plain-language account screens.** Codes rather than links (links break across devices and confuse older users), one question per step, a live strength line under new passwords, and friendly messages for every server error.
- **Security lives on the server.** Row Level Security protects every row, and a restrictive policy makes two-step accounts finish the second step before any data is readable. The apps make no access decisions of their own: there are no client-side admin checks, because anything decided on a device can be changed by whoever holds it.
- **Tokens in protected storage.** Windows DPAPI, the iOS Keychain or Android Keystore, and `sessionStorage` on the web build. Never `localStorage`, where any script on the page could read a long-lived token.
- **Device checks are for friendliness.** Password rules (at least 10 characters, not common, not the email name, no runs like 1234), a breached-password lookup that sends only a 5-character hash prefix, and a wait that grows after five wrong tries give quick feedback. The server's rate limits and password policy are the real protection (`CLOUD_SYNC_SETUP.md`).

## Mobile Feel

The mobile version (`mobile/`, React Native + Expo) doesn't copy the desktop layout. It has five bottom tabs (Today, Study, Create, Train, Progress), one main action per screen, large targets, and native share sheets and file pickers. The desktop tab bar uses the same five destinations, across the top of the window.

Why React Native + Expo rather than Kivy or Flutter: the controls are real native ones, so TalkBack and VoiceOver work. For this audience that is non-negotiable, and Kivy has no screen-reader support. It runs on an actual phone straight away through Expo Go, needing no Mac or Android SDK, and one TypeScript codebase also gives a web build and a straightforward path to cloud sync.

Rules carried over from the desktop:

- **Colour and type:** the same WCAG AA palette, text on fills chosen by contrast, and the Comfort / Large / Extra Large text sizes. The phone's own font-size setting applies on top.
- **Touch and screen readers:** targets are at least 44–52pt. Every control has an accessibility role and label. Groups of choices are radio groups, and toggles are switches.
- **Calm results:** Smart Check results and puzzle feedback are announced politely (live regions), and the simple-language wording matches the desktop's.
- **Never rushed:** puzzles show a countdown and an "I'm ready" button. More time doubles every timer and slows the voice.
- **Ending a session:** every review ends with a summary of how many cards were reviewed and remembered, and which were missed. Duolingo's end-of-lesson screen is the model.
- **Speed, the native way:** tabs and screens out of sight are frozen (`freezeOnBlur`): they keep their place and catch up when shown, instead of redrawing on every change. Long lists use `ScreenList`, a virtualised `FlatList` that draws only the rows near the screen. The store saves in the background (`deferWrites`): a change updates the screens at once and reaches storage about 0.4s later, in one compact write for however many changes came in, and `flush()` writes it straight away whenever the app leaves the screen.

Behaviour lives in `mobile/src/core/`, a line-by-line port of `latest_app/memorypal/`. Parity tests (`tools/parity/make_fixtures.py`) check that both versions give identical results. Change the logic on both sides together, regenerate the fixtures, and run the tests.

### First launch and sync (v77)

- A new install opens on sign-in (or create an account, or "Continue without an account"), then the setup questions, then Today. The choice is remembered per device in the sync state (`account_prompted`), so the page shows once.
- Sync is automatic once signed in: a few seconds after a change, on opening (or coming back to) the app, and every five minutes. "Sync automatically" in Account & sync turns it off; "Sync now" is always there. The phone's Today header and the desktop's page header show where sync stands.
- Email confirmation and reset codes are described as "the code from the email", because their length is a Supabase setting (Authentication → Sign In / Providers → Email → Email OTP Length).
