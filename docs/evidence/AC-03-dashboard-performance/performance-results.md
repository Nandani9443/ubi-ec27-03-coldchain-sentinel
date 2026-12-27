# AC-03 — Dashboard Performance Evidence

## Objective
Verify dashboard data API response time for a database containing 500 shipments.

## Environment
- Docker Compose stack
- PostgreSQL database
- FastAPI backend
- React frontend

## Measurements

| Measurement | Result |
|---|---:|
| Total shipments | 500 |
| Dashboard recent shipments returned | 8 |
| Dashboard summary API | 0.246 seconds |
| Shipments API (100 records) | 0.095 seconds |
| Combined dashboard API calls | 0.072 seconds |
| Acceptance target | Under 2 seconds |

## Method
Used PowerShell Stopwatch and Invoke-RestMethod to measure:
1. GET /dashboard/summary
2. GET /shipments?skip=0&limit=8

The frontend executes these two requests concurrently using Promise.all().

## Result
PASS — Combined API response time was 0.072 seconds, below the 2-second target.

Note: This measures backend API response time, not complete browser rendering time. Browser-side measurement remains supplementary evidence.
