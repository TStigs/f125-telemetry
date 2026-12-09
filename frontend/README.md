# F1 Telemetry Hub — Frontend

React 19 + TypeScript + Vite single-page dashboard with zero third-party chart or UI libraries.

See the root [README.md](../README.md) for full architecture, backend setup, and console/PC UDP configuration.

## Scripts

```bash
npm install
npm run dev      # Start Vite dev server (default http://localhost:5173)
npm run lint     # Run Oxlint checks
npm run build    # Type-check with tsc and produce production bundle in dist/
npm run preview  # Preview the built bundle locally
```

## API Base URL

By default, the frontend calls `<current-protocol>//<current-hostname>:8000`, which works on both `localhost` and LAN devices (such as a tablet Pit Wall). To override it, set `VITE_API_BASE` in `frontend/.env.local`.
