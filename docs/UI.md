# Warden UI

How the frontend is put together and the rules every page follows. Read this before adding a page or a
feature screen.

## Who it is for

Two kinds of people open Warden:

- **Developers** investigating an error, a slow endpoint, a failing cron or a noisy server.
- **Leaders who are not developers** checking how a product is doing (errors, AI usage, server health)
  without having to learn the tool.

So every screen must answer "what is this page and what should I look at first" in plain Spanish, and
technical words are explained where they appear.

## Principles

1. **One way to move around.** Sidebar for sections, top-bar breadcrumbs for "where am I", tabs inside a
   page. No page invents its own navigation.
2. **Lead with the answer.** Title, one line that says what the page is for, then the state that matters
   (KPI row, the exception, the meters). Secondary detail lives behind tabs or collapsed sections.
3. **Less at once.** Long pages are split into tabs; raw data (contexts, extra data, grouping, JSON) starts
   collapsed. At most one primary (green) action per view.
4. **Explain the jargon.** p95, 5xx, DSN, release, Apdex, TPM, tokens use `<Term>` (dotted underline +
   tooltip). Add new words to `GLOSSARY` in `components/Term.tsx`.
5. **Works on a phone.** No horizontal page scroll at 375 px. Wide tables scroll inside their own container;
   filters fold behind a button; the sidebar becomes a sheet.
6. **Keyboard first-class.** Every control is reachable and shows a focus ring. `Ctrl/⌘ B` collapses the
   sidebar.

## Visual world

The existing Warden identity is kept: *a watchtower at night*. Ink and paper surfaces, a near-black
sidebar, and one saturated color, the Pattern green lamp, used only for "now / here / go": the active route,
the primary action, the current hour in charts, the failing line in a stack trace. Everything else is quiet.

- **Type:** Inter for UI and data, Space Grotesk for titles, JetBrains Mono for code and identifiers.
  Fixed rem scale; page titles 22–24 px.
- **Color tokens:** `styles/index.css` (`--bg`, `--surface`, `--text`, `--muted`, `--accent`, `--danger`,
  `--lv-*`, `--sb-*`), with light and dark values. `styles/app.css` maps them onto Tailwind/shadcn names
  (`bg-background`, `text-muted-foreground`, `bg-primary`, `bg-sidebar`, …), so both systems share one palette
  and one theme switch (system / light / dark from the user menu).
- **Radius:** 6–10 px for controls, 14 px for cards. Elevation is either a border or a shadow, never both.

## Stack

| Piece | Version | Notes |
|---|---|---|
| Tailwind CSS (`@tailwindcss/vite`) | 4.3.3 | Theme + utilities only. **No preflight**: `index.css` keeps its own reset. |
| shadcn/ui components | copied into `src/components/ui/` | Button, Card, Badge, Tabs, Collapsible, Accordion, Breadcrumb, DropdownMenu, Sheet, Dialog, Tooltip, Table, Input, Select, Skeleton, Separator, ScrollArea |
| radix-ui | 1.8.1 | Primitives under the shadcn components |
| lucide-react | 1.58.0 | Only icon set. Use `<Icon name="…">` (`components/Icon.tsx`) so names stay consistent |
| class-variance-authority, clsx, tailwind-merge | 0.7.1 / 2.1.1 / 3.7.0 | `cn()` in `lib/cn.ts` |
| tw-animate-css | 1.4.0 | Enter/exit animations for menus, sheets, collapsibles |

### Cascade layers

`styles/app.css` declares `theme, base, controls, legacy, components, utilities` and **must be the first
import in `main.tsx`**.

- `controls`: the few defaults of the shadcn form controls that page CSS may override (field width, the
  native select chevron, native checkbox/radio accent color). It sits below `legacy` on purpose.
- `legacy`: `styles/index.css` and every `features/*/*.css` (each file is wrapped in `@layer legacy { … }`).
  Page layout, panels, tables and feature-specific pieces still live here.
- `utilities`: Tailwind classes, including every shadcn component's classes, beat everything above.

To size a control from page CSS, target its slot: `.my-toolbar [data-slot="native-select"] { width: auto; }`.
Height, padding and colors come from utilities, so change those with `className` at the call site.

### Controls

There are no `.btn`, `.icon-btn`, `.input`, `.select`, `.textarea`, `.switch` or `.filter-select` classes
any more. Use:

| Need | Component |
|---|---|
| Button | `<Button variant="default \| outline \| ghost \| destructive \| secondary \| link" size="default \| sm \| lg \| icon \| icon-sm \| icon-xs">` |
| A link that looks like a button | `<Link className={buttonVariants({ variant, size })}>` |
| Text field / text area | `<Input>`, `<Textarea>` |
| Dropdown of options | `<NativeSelect>` (a real `<select>`, keeps `onChange(e.target.value)`), or the Radix `<Select>` when you need custom items |
| Compact filter in a toolbar | `<FilterSelect>` (icon + select pill) |
| On/off | `<Switch>` + `<Label htmlFor>` |
| Status / role chip | `<Badge variant>` |
| Secondary and destructive page actions | `<MoreActions items>` (the "…" menu) |

Legacy-to-shadcn mapping used in the migration: `btn-primary`→`default`, `btn-secondary`→`outline`,
`btn-ghost`→`ghost`, `btn-danger`→`destructive`, `btn-sm`→`sm`, `icon-btn`→`ghost icon`,
`icon-btn-sm`→`icon-xs`, `icon-btn-bordered`→`outline`, `input-bare`/`select-bare`→ borderless utilities.

## Jerarquía de información

Rules applied in the fourth pass, from the ui-ux-pro-max review (style "Data-Dense Dashboard", WCAG AA,
pre-delivery checklist) adapted to Warden's own identity (dark sidebar, one green accent; the skill's
blue/amber palette and Fira fonts were deliberately not adopted).

**Above the fold answers three questions: is it OK, what's wrong, what do I do.** Every detail page follows
the same order:

1. **Header**: title, status badge, one main action; rare and destructive actions in the "…" menu or popover.
2. **Summary**: 3–5 key numbers in a `KpiRow` (units and human formats: `1,2 k`, `3,4 s`, `12 %`; color only
   for status).
3. **Primary content**: the thing itself (stack trace, waterfall, player, flame graph, chart).
4. **Secondary**: `SectionTabs` or collapsible `Section`s, each closed one with a summary line
   ("Contextos · Navegador · Sistema operativo · Runtime").
5. **Detalles técnicos**: a `Disclosure` at the end with ids, SDK, raw attributes and the full JSON.

Per view type:

| View | Above the fold | Moved down / behind |
|---|---|---|
| Issue | Title + level dot, Resolver / Ignorar / Asignar, events · users · first/last seen, stack trace | Bookmark/follow stay as icons; next-release, external issue and delete in "Más acciones"; contexts, tags, extra data, grouping collapsed; server, platform, SDK and event JSON in "Detalles técnicos" |
| Trace / AI run | Root transaction name, OK / Con fallas, duration · spans · errors, waterfall | Span detail opens in a side drawer (Sheet): summary first, span id and attributes in "Detalles técnicos" |
| Log line | Line, level, time, origin, environment/release, labels | Surrounding lines and attributes/extracted fields/trace ids collapsed |
| Project → Servidor | One block per server with 4 key numbers; silent servers collapsed with a one-line summary | Services, history charts, website traffic and disk in tabs inside the block |
| Release | KPIs (new issues, regressions, events, commits, deploys) and the commits/issues tabs | Dates, ref, URL and deploys per environment in "Detalles de la versión" |
| Profile | Flame graph, slowest functions, start / environment / release | Platform, runtime, OS, SDK, ids in "Detalles técnicos" |
| Grabación | KPIs (duration, errors, browser, start), player + timeline | Session facts and visited pages collapsed |
| Team / Organization | Members and projects counts; members first | Rename and delete under an "Ajustes"/"General" tab (a select on phones) |
| Project home / Org home | Unresolved, events in 24 h, then the list | — |

**Tables**: only the important columns are always visible; secondary ones are explicit by breakpoint
(`max-xl:hidden` for p50/p75/per-minute, cached tokens, tool counts; `max-lg:hidden` for Apdex). Below
`sm`, rows become `DataCard`s with 4 fields; the full row is one click away on its own detail page
(issue, transaction summary, trace drawer).

**Checklist** (applied app-wide): text contrast ≥ 4.5:1 in both themes (muted text is #737373 on light,
#a3a3a3 on dark), visible focus rings, `cursor: pointer` on every clickable control, 44 px targets on touch
screens (`pointer: coarse`), no layout shift on hover (color/background only), `prefers-reduced-motion`
disables animations, no horizontal page scroll at 375 / 768 / 1024 / 1440.

## Navigation model (`layout/`)

- **`nav.ts`** builds the sidebar from the feature registry. Each `projectNav` / `orgNav` entry in a feature's
  `index.tsx` declares `label`, `icon`, `group` (`monitor`, `infra`, `delivery`, `settings`) and a one-line
  `description`. That description is shown under the page title when the page gives none.
- **Sidebar** (`AppShell.tsx`): organization switcher, project switcher (keeps the current section when you
  change project), then collapsible groups:
  - *Monitoreo*: Issues, Rendimiento, IA, Logs, Grabaciones, Profiling, Feedback
  - *Infraestructura*: Servidor, Uptime, Crons
  - *Versiones y avisos*: Releases, Alertas
  - *Configuración*: Repositorios, Privacidad, Ajustes del proyecto
  - *Organización*: Proyectos, Servidores, Integraciones, Organización

  Desktop: collapses to an icon rail with tooltips (remembered per browser). Below 1024 px: a sheet.
- **Breadcrumbs**: pages pass `crumbs` to `PageHeader`; it publishes them to the top bar (`crumbs.ts`).
  Pages without crumbs get Org › Proyecto › Sección automatically. On phones only the last two steps show.

## Page anatomy

```tsx
<div className="page">                      {/* or page-wide / page-narrow */}
  <PageHeader
    title="Logs"
    description="Una línea en español claro."   // optional: falls back to the nav description
    crumbs={[{ label: org.name, to: … }, { label: project.name, to: … }, { label: "Logs" }]}
    actions={<Button>Una acción principal</Button>}
  />
  {/* KPI row when the page has numbers that matter */}
  {/* Tabs for big pages */}
  <SectionTabs label="…" tabs={[{ id: "general", label: "General", icon: "settings", content: … }]} />
</div>
```

- **`SectionTabs`** (`components/SectionTabs.tsx`): in-page tabs synced to the URL hash, so
  `settings#claves` deep links and the back button work. Used by project settings, the server page and the
  AI page.
- **`RouteTabs`**: tabs where each tab is a route (organization settings).
- **`KpiRow` / `Kpi`** (`components/Kpi.tsx`): the headline numbers under the header (servers, crons, uptime).
  `tone="bad" | "warn" | "good"` colors the value.
- **`Disclosure`** (`components/Disclosure.tsx`): one row that opens secondary content: setup guides, query
  help, "other tools and endpoints", advanced form sections (cron tolerances, uptime validation), the SDK
  recommendation on Privacidad. `variant="plain"` inside a panel, `"card"` on its own.
- **`MobileFold`** (`components/MobileFold.tsx`): filter rows that fold behind a "Filtros" button below 640 px
  (issues, logs, performance/IA filter bar, audit log). Shows how many filters are active.
- **`DataCard` / `DataCardList`** (`components/DataCard.tsx`): the phone version of a table row. Render the
  list with the table hidden below `sm` (`hidden sm:block`). Used by IA runs, Grabaciones, Auditoría,
  server projects/services/alerts and Releases. Dense numeric grids (models, tools, devices, vhosts) keep
  in-box horizontal scroll instead.
- **`SectionTabs nested`**: when the page already shows a row of tabs above (organization settings), the
  second level becomes a select on phones.
- **`Term` / `TermIcon`**: `Term` underlines a word and explains it on hover/focus; `TermIcon` is the small
  "?" to put *next to* a control that is already a button (sortable column headers), never inside it.
- **Event `Section`** (`components/event/EventSections.tsx`): collapsible; pass `defaultOpen={false}` and a
  short `summary` for secondary blocks.
- **States**: `LoadingBlock` / `Skeleton` while loading (no centered spinners), `EmptyState` that says what
  the page is for and how to start, `ErrorState` with a retry.
- **Menus**: `Menu` (`components/Menu.tsx`) keeps its render-prop API but is Radix underneath (portal,
  keyboard, collision-aware).

## Where each page stands

| Area | Treatment |
|---|---|
| Shell, breadcrumbs, issues list/detail, project & org settings | Tabs, collapsible event blocks, phone layout for rows |
| Logs | Description with LogQL tooltip, query examples (`Disclosure`), filters fold on phones; *Enviar logs y uso* split into tabs: from your app (snippets + endpoints behind a disclosure), from your servers (agent generator steps), usage & limits |
| Rendimiento / IA | Glossary on KPI tiles and sortable headers (`TermIcon`), filter bar folds on phones; IA detail tables in tabs |
| Releases | Glossary in description, cards instead of the table on phones, CI snippet behind a disclosure |
| Alertas | Description on the rule editor (three-step form); list keeps its tabs |
| Crons / Uptime | KPI rows, advanced editor sections collapsed, glossary on the intro |
| Privacidad | Tabs: Resumen (stats + SDK recommendation collapsed), Reglas, Retención, Purgar |
| Seguridad / Equipos / Auditoría | Descriptions, Seguridad split into Acceso / SSO / SCIM tabs, audit filters fold on phones |
| Servidores | KPI row on the list, alerts page in tabs (alertas, cuándo y a quién avisar, retención), host detail in tabs |
| Grabaciones | Phone cards on the list; player page with a KPI row, session details and visited pages collapsed, timeline filters beside the player |
| Profiling, Feedback, Login | Shell, shadcn controls and glossary; the layouts already read well |
| Crons / Uptime detail | One main action; test notification and delete in the "…" menu |
| Alertas de métricas | Optional filters folded (open automatically when set); threshold colors as dots, not stripes |

## Checklist for a new screen

- [ ] Nav entry with `icon`, `group` and `description`.
- [ ] `PageHeader` with crumbs; one primary action at most.
- [ ] Technical terms wrapped in `<Term>`.
- [ ] Long content split with `SectionTabs`; raw or advanced data in a `Disclosure` or a collapsed `Section`.
- [ ] Headline numbers in a `KpiRow` when the page has them; filters in a `MobileFold`.
- [ ] Loading, empty and error states.
- [ ] Checked at 390 px and 1440 px, light and dark, no horizontal page scroll.

## Local demo data

- `manage.py warden_demo_full --reset` fills every view: 32 issues (python/javascript, every level and
  status, assigned, regressed) with tags, breadcrumbs, contexts, users, traces and logs; releases with
  commits and deploys; ~500 transactions; ~260 AI runs; ~4,000 nginx/journald log lines; three servers with
  7 days of metrics; alert rules with history and a metric alert; teams, members, invitations, audit log,
  tokens, an integration, privacy rules; plus everything `warden_demo_more` adds (crons, uptime, replays,
  profiles, feedback).
- `manage.py warden_demo_full --only-live` keeps sending one server sample per minute so the demo hosts
  never show "Sin datos" while you review (Ctrl+C to stop).
- Both refuse to run unless `DEBUG` is on. Data is synthetic: example.com hosts, demo names, @example.com.
