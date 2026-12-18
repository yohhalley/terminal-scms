# OES React console spike (D-119)

React "islands" for the OES equipment console, behind
`OES_REACT_CONSOLE_SPIKE_ENABLED` (default **on** since D-125; set `false` as the kill switch). Spec:
`Dev Team Notes/Design/D-119 React live equipment console spike (OES).md`.

- **Fleet overview** (`#oes-react-fleet`): one row per CHE from
  `GET /equipment/live.json`, polled every 2 s.
- **Detail panel** (`#oes-react-detail`): the selected CHE from
  `GET /equipment/<id>/live.json`, polled every 2 s only while a CHE is selected
  and the tab is visible.
- Clicking a row, or a CHE on the drawn map, selects it **without a page reload**;
  `?equipment=<id>` is kept in the URL with `history.replaceState`. The map gets
  this through its `navigate` option, which the template passes only with the
  flag on.
- Operator wording comes only from the backend (current-action tag and summary,
  the No-result fields, `action_details`). The old list and inspector stay on the
  page for comparison.

With the flag off the template renders none of this (no mount nodes, no bundle,
the map reloads on click as before); `test_d119_react_console_template.py`
checks the page is byte for byte the template without the spike blocks.

## Build

Needs Node 22 (CI uses 22; `engines` asks for >= 22.12).

```sh
cd apps/terminal-oes/frontend
npm ci
npm run build        # tsc --noEmit, then vite build
npm run check:bundle # inline-safety check and raw/gzip size
npm test             # vitest
```

`npm run build` writes **one IIFE bundle** (React included) to
`../execution/static/execution/react_console_spike.js`. That file is
**committed**: the OES container serves no static files, so
`equipment_live_tags.equipment_console_react_spike_script` inlines it into the
page, and the Docker image needs no Node stage. Always commit the rebuilt bundle
with its source change: CI rebuilds it in the `terminal-oes` job and fails on
any difference (`git diff --exit-code`). The bundle must never contain
`</script` or `<!--` (the template tag refuses it; `check:bundle` checks it).

## Layout

- `src/main.tsx`: mounts the islands and exposes `window.OesReactConsoleSpike`
  (`navigate(url)` for the map, `select(id)`).
- `src/poller.ts`: the polling source (2 s, ETag/304, timeout, pause while
  hidden, no callbacks after `stop()`). An SSE source can replace it later
  (D-119 §6) without changing the components.
- `src/selection.ts`: the selected CHE and the URL sync.
- `src/env.tsx`: `useLivePoll` and `useSelectedId`.
- `src/FleetOverview.tsx`, `src/DetailPanel.tsx`: the islands.
- `src/format.ts`: the vanilla console's display rules (status dot, energy/fuel,
  facts, terminal time).
- Tests: `src/*.test.ts(x)` (Vitest + jsdom). `islands.test.tsx` also loads the
  real `equipment_console_layout.js` and the template's `navigate` option.
