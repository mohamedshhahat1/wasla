# Wasla's design language

The rules every screen follows, from ADR-206 on (it replaces ADR-195's design rules). Screens
compose components; components read role tokens; only `src/tokens.css` holds raw values. A later
look changes `tokens.css` and the components here - the screens follow.

## Where the look comes from

Wasla's console and customer app take the look of the **Tend** admin template (codeandchill.store),
whose licence the owner bought on 2026-11-15 (ADR-206). Every line of Wasla's code is our own: the
template's CSS, JavaScript, markup, images and icons are never copied into this repository. What
is taken is the design - the layout, the type scale, the shapes, the depth and the motion - with
one change: **every green is the blue of the same lightness and contrast**. Green stays only where
it means OK (Confirmed, Opted in, Connected, Live).

## Colours

Each blue keeps the template's lightness and contrast; only the hue moves to Wasla's (OKLCH h ≈ 259,
HSL 205-225, which `test/tokens.test.ts` holds).

| Role token               | Template (green) | Light            | Dark             | Where                                            |
| ------------------------ | ---------------- | ---------------- | ---------------- | ------------------------------------------------ |
| `canvas`                 | #EEF2EF          | #EEF1F5          | #0A111D          | the page                                         |
| `glow-start`, `glow-end` | #D7EFE4, #E6EEF6 | #DDE9FC          | #10213B          | the two soft glows at the top of the page        |
| `surface`                | #FBFCFB          | #FBFCFD          | #101B2B          | cards                                            |
| `surface-raised`         | #FFFFFF          | #FFFFFF          | #19273D          | menus, dialogs, fields, the top bar's pills      |
| `secondary-subtle`       | ink at 5.5 %     | #EEF0F2          | #1D2837          | wells: pills, segmented controls, soft buttons   |
| `border`                 | ink at 8.6 %     | #E4E7EC          | #222C3B          | hairlines                                        |
| `border-strong`          | -                | #7A869A          | #6C7D98          | field boundaries (3:1, WCAG 1.4.11)              |
| `brand`                  | #0F2D29          | #0C264D          | #0C1727          | the sidebar                                      |
| `console`                | -                | #153E7D          | #10213F          | the console's sidebar                            |
| `side-pill`              | #C4ECD9          | #D0E2FE          | #98BAEF          | the current navigation entry                     |
| `text`                   | #10231F          | #0E1E39          | #E8EDF4          | words                                            |
| `text-muted`             | #586A65          | #556681          | #A3ACBA          | quieter words (5.1:1 or more)                    |
| `text-faint`             | #8A9994          | #8C96A5          | #6C7D98          | decoration only - never words that matter        |
| `primary`                | #0D5C55          | #094AA3          | #98BAEF          | the one main action of a view, links             |
| `action`                 | #1FA855          | #1C5FC2          | #89B4F6          | messaging actions and counts (6.06:1 with white) |
| `chart-1`, `chart-2`     | #138A7E, #4FBF93 | #2F74D6, #7CA8ED | #79A9F5, #A1BDE9 | chart series                                     |
| `data-cyan`              | #4C94DC (sky)    | #08A1BB          | #48BFD9          | a category that would clash with the blues       |

The template's bright green button carried white text at 3.09:1; Wasla's `action` blue is the one
that gives 6.06:1. `data-lilac`, `-apricot`, `-coral`, `-sand` and `-tick` are the template's own
category colours and stay; a data colour always has a label beside it.

**Status** - red, amber and green - means a state only, always with words and an icon. Green is the
only green left in the product (ADR-206). **The WhatsApp logo** is drawn in white or in the text
colour, never in blue (Meta's brand rules allow its green, black or white only).

**Dark theme.** The same roles, redefined under `[data-theme="dark"]`. In the two apps the theme
follows the system until the viewer chooses one with the switch in the top bar; the choice is kept
in `packages/session/src/preferences-storage.ts` (the allow-listed preferences file, key
`wasla.theme`, never a token). The marketing site stays light.

**Contrast** (computed by `test/tokens.test.ts`, every role pair): text 4.5:1; boundaries,
indicators and focus 3:1. The focus ring is #3B82F6 on a 2px offset; on the sidebar it is the light
`focus-inverse`.

## Type

- **Geist** for Latin text, **IBM Plex Sans Arabic** for Arabic - one stack, the browser picks per
  letter. Both self-hosted (OFL-1.1). Geist Mono for IDs and codes.
- Base 14px. Sizes 11.5 (pills, labels) / 12 / 13 / 13.5 (buttons) / 14 / 15 / 18 / 22 / 30
  (stat figures) / 36 (the page heading). Fields are 16px on a phone (no iOS zoom).
- Weights 400 / 500 / 600 / 650 (buttons) / 700 (headings, pills) / 900 (stat figures).
- Headings tight (1.1) with negative tracking (-0.035em); stat figures -0.04em and tabular.
- **Uppercase section labels** ("WORKSPACE", "TAGS") through `SectionLabel` / `.wasla-label` only:
  11.5px, 700, +0.06em; no extra tracking in Arabic. CSS upper-casing follows the page's `lang`, so
  Turkish gets its dotted capital İ. Apps never use the `uppercase` utility or write capitals.
- A small muted line above a page heading (the date, the workspace) is part of the look.

## Space, shape, depth

- Spacing 2 / 4 / 8 / 12 / 16 / 20 / 24 / 32 / 40 / 48 / 64 / 96; the page gutter is
  clamp(16px, 1.8vw, 30px); cards sit 16-20px apart.
- Corners: cards 22, tiles and popovers 16, fields 12, small tiles 8, the navigation entry 14;
  buttons, pills and segmented controls are full pills.
- Shadows are the ink at low alpha: a hairline shadow plus a long soft one (`shadow-sm`, cards);
  `shadow-lg` for menus and dialogs; the primary and action buttons carry a soft glow of their blue.

## The frame (`AppShell`)

- **The sidebar** - the dark `brand` at the inline start from 1024px, 248px wide, its own scroll:
  the wordmark (a light-blue tile, the name, the workspace under it), an uppercase section label,
  the navigation (44px entries, 14px corners; the current one on a light-blue pill that slides to
  the entry that becomes current), and at the bottom a status card (live updates now).
- **The top bar** floats on the canvas - no band: the menu button on a phone, then at the inline end
  the workspace switcher, the theme switch and the account menu, as white raised pills.
- **The page** opens with `PageHeader` (the small line, the 36px bold heading, the actions) and is
  built from cards. On load the page's blocks fade up one after another (520ms, 60ms apart; none
  under reduced motion).
- **No dark top band and no blue footer.** The footer is a quiet line of links.
- Below 1024px the sidebar is a sheet from the inline start (mirrored in RTL).
- The console is the same frame with its own sidebar blue (`console`).

Navigation shows only what exists (`apps/web/lib/navigation.ts`); never a disabled entry or a
"coming soon".

## Buttons

| Variant     | Look                                      | Use                              |
| ----------- | ----------------------------------------- | -------------------------------- |
| `primary`   | the deep blue with its glow, light text   | the one main action of a view    |
| `action`    | the bright blue with its glow, white text | messaging actions (send, remind) |
| `secondary` | the card white with a hairline            | other actions                    |
| `soft`      | the well                                  | quiet repeated actions in a list |
| `ghost`     | no fill, the well on hover                | quiet actions inside a group     |
| `danger`    | the status red                            | destructive actions only         |

42px pills (`sm`: 32px, dense lists on a wide screen only), 13.5px in the 650 weight. Every state
has a look: hover (colour, at once), pressed (`scale(0.97)`), focus-visible (the ring at once),
disabled (the well with muted text), busy (a turning ring before the unchanged label). Icon buttons
are 40px circles (`raised`: white with a hairline, for the top bar and card titles). `Link` is
underlined.

## Composites

`AppShell`, `NavList`, `SidebarCard`, `ThemeToggle`; `Card` (22px, the hairline, the soft shadow)
and `CardHeader` (an icon, the bold title, a quiet line or the round ↗ at the end); `PageHeader`;
`SectionLabel`; `StatCard` (an icon well and the label, the 30px heavy figure, a pill beside it);
`Badge` (the 11.5px pill, words and an icon); `CountBadge` (the action blue); `SegmentedControl`
and `Tabs` (the pill in a well); `Meter`; `LiveIndicator` (a white pill with a still dot, green when
live; a card on the sidebar); `Wordmark`; `AuthLayout`, `BrandPanel`; `EmptyState`, `ErrorState`,
`StatusState`, `Banner`. None holds product logic or calls the API.

## Motion

| Token              | Value                          | For                                     |
| ------------------ | ------------------------------ | --------------------------------------- |
| `--motion-press`   | 120 ms                         | button press                            |
| `--motion-fast`    | 150 ms                         | hover colour, tooltips, every exit      |
| `--motion-base`    | 200 ms                         | popovers, menus, toasts entering        |
| `--motion-slow`    | 240 ms                         | dialogs, the sheet, the navigation pill |
| `--motion-rise`    | 520 ms                         | the page's blocks fading up on load     |
| `--motion-stagger` | 60 ms                          | the gap between two blocks              |
| `--ease-out`       | cubic-bezier(0.2, 0.8, 0.2, 1) | the template's ease, for everything     |

Colours change at once; the focus ring never animates; nothing loops but the busy ring. Under
`prefers-reduced-motion: reduce` every duration is 0 and no animation runs (a Playwright test
asserts it). Accessibility scans wait for finite animations to end before they read contrast.

## Colour roles in CI

`tokens.roles.json` gives every colour token one role: dominant, secondary, accent, text, status
and data. `scripts/measure-colour-roles.mjs` classifies a screenshot's pixels by role (nearest
token in OKLab) and frontend.yml checks the signed-out and signed-in screens at 1280 and 390, in
English and Arabic. Each screen keeps its hard limits (dominant ≥ 45 %, accent ≤ 15 %, status ≤ 3 %
without an error, text and anti-aliasing ≤ 25 %); the averages per width keep to bands measured on
this design (ADR-206) - the accent is small on purpose, the sidebar carries the secondary on a wide
screen:

| Width | Measured (dominant / secondary / accent) | Bands               |
| ----- | ---------------------------------------- | ------------------- |
| 1280  | 66.9 / 31.0 / 2.0                        | 60-75 / 24-38 / 1-6 |
| 390   | 69.7 / 27.3 / 2.7                        | 62-77 / 20-34 / 1-6 |

## Inherited rules that still hold

The signed-in shell's gates and banners (ADR-196), the inbox's panes, rows, bubbles, media and
composer (ADR-198) keep their structure and words; they draw in the new tokens. Cards are not
landmarks; a status always has words and an icon; customer text is text (`dir="auto"`, `<bdi>`).

## The frame, home and the inbox (ADR-206, item 8)

**The frame.** Sidebar 248px from 1024px, a 76px icon rail from 768px, a floating bottom bar (four entries and "More") on a
phone. The top bar holds search, the clock with the live state, theme, notices and "New".

**Home** opens with the date and a greeting on the canvas, two actions, four stat cards (no icons on a phone, two a row),
then the lead board beside who waits, and the panels under them. A panel opens with an icon, a title and a round link.

**The inbox** is three cards side by side with a gap - the list, the conversation, the customer panel - and one card at a
time on a phone. The selected row is `info-subtle`; an unread row has its name in bold, its preview in the text colour and
its time in `primary`, beside the count. Our bubbles are `info-subtle`, the customer's white with a hairline, on a dotted
ground (`.wasla-dots`). `Avatar` shows a customer's initials (a person's outline for a bare number); its tint is picked from
the name, means nothing, and is hidden from screen readers.

The composer is one rounded well holding the tools and the field, with a round Send beside it. With no conversation open, the
middle card says so and the end card lists who waits.

The sections below were written under ADR-195: their words hold, their colours come from the tokens above, and the
heading and filter bands they mention are gone - headings and filters sit on the canvas, a record's header is a card.

## Customers and leads (FE-5, ADR-199)

**Lists.** `/contacts` and `/leads` are one column: the page heading, a filter band on `secondary-subtle` (the search and
the filters - the screen's secondary), then the rows in one white card with "Load more" under them. A row is one link, two
or three lines on a phone: who (bold, in `<bdi>`), then the number or the interest, then quiet facts; from 1024px the same
row falls into columns under quiet titles (ADR-206). No horizontal scroll at 390. `/leads` has the page's one primary, "New lead"; `/contacts` has none.

**A record page** opens with RecordHeader on a `secondary-subtle` band - the name as the h1, what stands beside it (a
status, "Opted out"), a quiet line under it. A lead's judgements (score, owner, other details) sit on the same surface
(RecordPanel); with the header band they are the page's 30 %, measured (FE5_CUSTOMERS.md). The rest are white cards, two columns from 1024 px (who and consent beside conversations and leads;
fields beside notes and activity) and one column below, in that reading order.

**Inline edit** swaps text for a field without motion: Enter saves, Escape cancels, focus returns to the control that
opened it, the bound as a counter, the error under the field. Save is primary only while the field is open.

**Status.** New, Contacted, Qualified and Proposal are neutral badges; Won uses `success`, Lost `danger`, "Opted out"
`warning` - status colour only for those three, always with the word. The status control lists only the moves the API
offers; with none it draws no menu, only words ("Won - closed"). A change someone else made first is an inline line that
says where the record stands now. The score is a number with its label; no colour scale.

**Roles.** A control a role cannot use is absent, never disabled: a member sees an owner as text and no "Clear opt-out".

**Notes and the timeline.** Notes are plain text with their line breaks (`dir="auto"`), newest first, with no edit or
delete; a link is a button that asks first. The timeline is one sentence per entry with a small round mark for who acted
(a person, the AI, the system); previous and new values sit under it, each in `<bdi>`.

**The statistics strip** is four plain StatCards of counts for owners and administrators - no chart, no accent.

**PreviewNotice** is the sign-in page's layout with one sentence and one primary link; it exists only in a preview build
without an API.

**Motion.** Nothing on rows, badges, timeline entries, the inline edit's swap or a status landing; the dialog and the menu
are FE-1's. 0 s under reduced motion.

| Skill (FE-5)    | Decided                                                                                               |
| --------------- | ----------------------------------------------------------------------------------------------------- |
| ui-ux-pro-max   | inline-edit keys and focus return, errors beside their control, list rows instead of a table at 390   |
| taste-skill     | the filter band as the secondary, one primary per view, plain stat cards against the hero-metric look |
| emil-design-eng | no motion on rows, badges, the edit swap and the timeline                                             |
| impeccable      | the context and audit of the new screens (FE5_CUSTOMERS.md)                                           |

## The AI agent and knowledge (FE-6, ADR-200)

**The agent page** reads in one order: who it is, what it is told, how it behaves, what it may use, whether it answers.
Identity, Instructions and Behaviour are white cards; the head (RecordHeader) and "Whether it answers" (RecordPanel) are
the `secondary-subtle` surfaces - the page's 30 %. The instructions are a plain Textarea with a counter ("1,234 / 20,000"
from the deployment's bound) that speaks only near the bound; nothing is rendered as Markdown. Save and Discard sit in one
sticky bar at the foot of the form; Save is the page's one primary, enabled only while something changed.

**Who answers** is said in words, never by colour alone: "Answers customers" is an icon and words in the accent role (it is
not a status); Active is a `success` badge, Draft and Disabled neutral. Each state has its sentence ("Draft - not
answering customers."). "Make default" exists only for an active agent. Turning off the agent that answers opens a dialog
whose Cancel is focused first and whose action is `danger`.

**Tools** are rows on white inside the tools card: the name, one line on what it does, a Switch on the inline end. The
switch reports and waits - nothing moves before the answer. search_knowledge's scope sits under its row on
`secondary-subtle`: "Every knowledge base" or "Only these", with a checkbox per base. A member sees "On" / "Off" as words.

**Documents** are rows (DocumentRow): the title, the status badge (Ready `success`, Failed `danger`, Waiting and Indexing
neutral), then type, size and time; "Needs re-indexing" and "Re-indexing..." as quiet words. A row is one button that opens
the document panel - a pane beside the list from 1024 px, a drawer below. Statuses change on their own: one polite live
region per list says what settled ("2 documents ready."), never one announcement per row.

**Upload** is a dialog with a labelled file chooser whose one keyboard stop is a button; the pre-check's refusal is said
under it before anything is sent, with the server's own limits in the page's units ("This file is 412 kB; PDF files can be
up to 300 kB"). No drag-and-drop library; one file at a time.

**Destructive cascades** (a knowledge base with documents) ask for the name to be typed (FE-3's confirmation, `@wasla/ui`'s
ConfirmDialog) and say how many documents go with it, from the rows already loaded ("At least 25" while more pages exist).

**Home's warnings** are warning Banners above the checklist: "No AI agent is answering customers." for every role, with
the way to fix it for owners and administrators; the unreachable-knowledge one for owners and administrators only.

**The neutral badge on the secondary band** (FEF-39) carries an inset ring in the `border-strong` role: its fill is the
band's own colour, so without the ring the pill disappeared. Measured 3.08:1 against `secondary-subtle` (1.4.11); inset, so
no badge grows.

**Motion.** A badge changing status, a switch and the panel use FE-1's tokens; "Indexing" is a word, never a spinner that
loops. 0 s under reduced motion.

| Skill (FE-6)    | Decided                                                                                                   |
| --------------- | --------------------------------------------------------------------------------------------------------- |
| ui-ux-pro-max   | the agent page's order, the status sentences, pre-checks said before sending, one live region per list    |
| taste-skill     | the 30 % on the head and the status panel, one primary per view, no "AI" gradients, glow or sparkle icons |
| emil-design-eng | no looping "processing" cue, the switch and badge changes on FE-1's tokens, nothing animates under reduce |
| impeccable      | the audit of the new screens and of FE-5's three leftovers (FE6_AI_KNOWLEDGE.md)                          |

## Team, settings and the account (FE-7, ADR-201)

**Members and invitations** are rows (MemberRow, InvitationRow) on white: the name and the address isolated in `<bdi>`,
the role as a RoleBadge (the owner alone in the accent role, with its shield icon; administrator on `secondary-subtle`;
member outlined), then "Joined 3 days ago" with the exact moment for a screen reader. A row draws only the actions the
viewer may take - absent, never disabled: an administrator never sees Remove on an owner, nobody sees it on the last
owner, and the last owner's own row says what to do instead of offering Leave. Every action that changes who has access
opens a dialog that says what happens; nothing is optimistic. When the pressed control goes, the page heading takes
the focus.

**The settings area** has its own navigation (SettingsNav): a list beside the page from `md`, a wrapped row of links on a
phone - always links, never a select. Workspace, Activity, Close workspace (the owner only) and Account. The workspace
form keeps one save bar at its foot: Save is the one primary and says it has nothing to do (`aria-disabled`) until a
field changes; Discard and "You have unsaved changes" appear with the change, and the bar sticks to the foot only then.

**The activity log** is a list of ActivityRows: who (a name, "Wasla", "Wasla support", "The AI agent", "A former member"),
what in words, on what - an action the catalogue has no words for is its code in a `code` element, as text. Before →
after only for role, name, address and time zone. "Load more" pages by the API's own bound and never animates.

**Danger zones** (DangerZone) are a white section with the `danger` border: a heading, what the action does as a short
list in the code's terms, and one `danger` button. Closing a workspace asks for its address typed exactly; closing an
account asks for one proof - the password or Google - never both, and lists the workspaces to hand over first.

## Billing (FE-8, ADR-202; the FE-8 leftovers, ADR-203)

**The billing area's tabs** (SettingsNav) sit beside the page from `md`, as the settings area's do, and never stack inside
the head band; on a phone they are a wrapped row inside the head band, which keeps the 30 % on the head there. **Plan
cards** are one a row below `xl`, two at `xl`, three from `2xl`: a card's words and its one button never break inside it.
**Amounts** an entitlement states are grouped in the screen's locale with Latin digits, and a byte limit is in gigabytes.

**Gated, out of the averages** (the owner's choice, 2026-11-21): every billing capture is held on every push to its
hard limits and its targets, and none is in the averages - the billing pages carry one primary each and would move the
1280 accent average, already at the band's floor. The pages (plan, return, invoices, an invoice, payment methods, usage,
capacity, the administrator's plan) keep the screen's own limits (status ≤ 3 %); a confirmation dialog captured as itself
(cancel, refund review, change role), the past-due plan page and a declined return are gate states (status ≤ 8 %).
