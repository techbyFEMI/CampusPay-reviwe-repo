# CampusPay Core — private technical review copy

This repository contains backend source code only. The frontend, production configuration, credentials, deployment instructions, secrets baseline, editor settings, and historical archive files are excluded.

## Source and scope

This snapshot was prepared from branch `codex/student-count-release`, commit `c62715c28cbbf3322bb37fdf596c9d8cc2e0e438`. It is a review snapshot of that feature branch, not a claim that the snapshot matches the production deployment. It has no upstream Git history or configured remote.

The code includes the FastAPI backend, Alembic migrations, backend tests, requirements, and non-archived architecture/product notes. It does not include the frontend.

## Safety

- Do not connect this copy to production services or data.
- Do not run migrations against a shared or production database. Use a disposable local database only.
- `.env.example` contains local-only database settings and blank provider credentials. Supply only sandbox/test credentials in a local `.env`; never commit it.
- The `load-tests/student-read-flow.js` file from the source checkout was not included: it is untracked, has no in-repository references, and lacks a staging-host guard.

## Layout

`app/` contains the API, domain, services, repositories, models, schemas, and provider adapters. `migrations/` contains Alembic migrations. `tests/` contains backend tests.

For review, start with `app/main.py`, then trace a feature through `app/api/`, `app/services/`, `app/repositories/`, and `app/models/`.
