# CampusPay Core — private technical review copy

This repository contains backend source code only. The frontend, production configuration, credentials, deployment instructions, secrets baseline, editor settings, and historical archive files are excluded.

## Source and scope

It is a review snapshot of that feature branch, not a claim that the snapshot matches the production deployment. It has no upstream Git history or configured remote.

The code includes the FastAPI backend, Alembic migrations, backend tests, requirements, and non-archived architecture/product notes. It does not include the frontend.


## Layout

`app/` contains the API, domain, services, repositories, models, schemas, and provider adapters. `migrations/` contains Alembic migrations. `tests/` contains backend tests.

For review, start with `app/main.py`, then trace a feature through `app/api/`, `app/services/`, `app/repositories/`, and `app/models/`.
