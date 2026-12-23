# DocuMind AI frontend

React 18 + Vite + Tailwind + pdf.js. The whole UI lives in `src/App.jsx`; `src/main.jsx` mounts it and `src/index.css` holds the light and dark theme tokens.

- **Documents** (`/`): upload PDFs, live indexing progress, table or grid view, search, sort, status filters, processing notes, retry and delete.
- **Ask** (`/workspace`): three resizable panels (sources, conversation, evidence). Answers are verified and cited; selecting a citation opens the exact page with the region highlighted. Calculations show each input and its source. Answers can be copied or regenerated, and conversations exported as Markdown.
- **Insights** (`/admin`): question outcomes, model usage, latency, and reliability (recovered vs unresolved failures, pipeline flow, failure log with retry).

## Develop

```bash
npm install
npm run dev        # http://localhost:5173, API defaults to http://localhost:8000
```

## Configuration

Resolved at runtime from `window.__DOCUMIND__` (`public/config.js`), then `VITE_API_URL` / `VITE_API_KEY`, then `http://localhost:8000`.

In Docker, `API_URL` and `API_KEY` environment variables are written into `config.js` at container start, so one image works for any host.
