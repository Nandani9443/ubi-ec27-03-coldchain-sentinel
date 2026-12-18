# ColdChain Sentinel Frontend

React and Vite single-page application for shipment monitoring and QA workflows.

## Setup

Use Node.js 20.19 or later (or 22.12 or later). From this directory:

```powershell
npm install
Copy-Item .env.example .env
```

Set `VITE_API_BASE_URL` in `.env` to the FastAPI origin. It defaults in the
application to `http://localhost:8000`. Do not place backend secrets in Vite
environment variables; variables prefixed with `VITE_` are exposed to browsers.

## Development

Start FastAPI separately, then run:

```powershell
npm run dev
```

Vite serves the application at `http://localhost:5173`. The production build is
created with `npm run build`; preview it locally with `npm run preview`.

## Current integration scope

Login, shipment listing/details, stored excursions and summaries, logger upload,
and disposition recommendation/approval call the existing API. The browser keeps
authentication tokens for the current tab session. The backend does not yet
provide reading-history, shipment filter, disposition-list, or SOP assistant
endpoints. Those screens explain the gap and do not display fabricated readings,
cited answers, or agent traces.
