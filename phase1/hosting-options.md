# Hosted services for CreatorOS: priced options (18 Dec 2026)

Update, 18 Dec 2026, 15:20: Hamdan declined the managed-services option ("No, look for opensource"). The open-source option is the first section below; the managed option is kept underneath for reference.

## Open-source option (current proposal)

Every piece of software is open source and free. What is not free is a machine that stays on all day, because the control plane and its database must always run.

| Need | Open-source software | Licence | Notes |
|---|---|---|---|
| Database | PostgreSQL 16 | PostgreSQL licence | Same database the tests already use |
| Backups and restore to a point in time | pgBackRest (or WAL-G as the fallback) | MIT | Writes backups to any S3-compatible store. A mirror of its README carries a maintenance notice from its long-time maintainer; check its status before relying on it, WAL-G is the fallback |
| File storage | Garage (or SeaweedFS) | AGPLv3 (SeaweedFS: Apache 2.0) | S3-compatible with pre-signed links, so `storage.py` works unchanged. Garage is light (about 50 MB of memory reported) but has no object versioning. MinIO is excluded: its free edition was put in maintenance mode in Dec 2025 and archived in Feb 2026 |
| Sign-in with passkeys | Pocket ID, behind OAuth2-Proxy | BSD-2 (OAuth2-Proxy: MIT) | Passkey-only sign-in, OpenID Connect certified, one small program |
| HTTPS | Caddy | Apache 2.0 | Automatic certificates |

AGPL (Garage) only asks for source code if the software is modified and offered as a service to others; running it unmodified for own use asks nothing.

### Where it runs

| Where | Monthly | Problems |
|---|---|---|
| Home PC | $0 | Must stay on all the time; Windows 10 is out of support (security item 14); the home connection uploads at about 6 Mbit/s, so rented workers would download footage from the PC at that speed, which Phase 0 showed wastes rented time. Workable for the database and control plane, not for footage |
| Oracle Cloud Always Free (Arm, 2 OCPU, 12 GB) | $0 | Limits were halved in 2026 without notice; idle instances can be reclaimed; many reports of instances disabled and no capacity to create new ones. Not safe as the one place that holds the truth |
| Small rented server (2 vCPU, 4 GB) | about $6 to $12 | Hetzner's cheapest Arm server is $5.99 to $6.99 a month in its US and Singapore regions after its June 2026 increase, but its cheap lines have repeatedly shown as unavailable to order. Other providers cost more for the same size |

### Proposal

One small rented server (about $6 to $12 a month) runs PostgreSQL, pgBackRest, Garage, Pocket ID, Caddy and the control plane, all open source. Backups go to a second place: the home PC (free) or Cloudflare R2's free 10 GB. Footage lives on the server's disk or an added volume. The home PC stays a worker and the backup copy, not the server.

Compared with the managed option: about $25 a month cheaper, but Claude and Hamdan run the database, backups and updates themselves. The restore rehearsal (a Phase 1 exit test) matters more, not less.

Not checked yet: exact server prices and stock on the day of ordering; Garage's handling of the upload content type found in slice 3; pgBackRest's maintenance status.

---

## Managed option (declined 18 Dec 2026, kept for reference)

For Hamdan's decision. Nothing has been opened or paid. All prices are US dollars from the providers' own pages on 17 and 18 Dec 2026 (some read from the providers' stored copies), before tax. Blueprint v2 section 9 asked for the database to be priced and the sign-in provider confirmed in Phase 0; that was missed and is done here.

What has to run all the time: the control plane (one program: web interface, worker protocol, workflow engine) and its database. The workflow engine keeps a connection to the database, so a database that "sleeps when idle" never sleeps and is billed as always on.

## Recommendation

| Need | Pick | Monthly | Why |
|---|---|---|---|
| Database | DigitalOcean Managed PostgreSQL, smallest plan (1 GiB RAM, 1 vCPU, 10 GiB) | $15.15 | Cheapest option with daily backups and restore to any point in the last 7 days included at no extra cost. Flat price |
| Control plane host | DigitalOcean App Platform, 1 shared vCPU, 1 GiB | $12.00 | Same provider as the database, so they talk over a private network. $5 plan (512 MiB) is probably too small for the workflow engine plus the web program |
| Sign-in | Cloudflare Access, free plan | $0 | Free for up to 50 users. Sits in front of the web interface; Hamdan signs in with his Google account, which carries his passkey once security item 1 is done. Workers keep using their own tokens |
| File storage | Cloudflare R2 | about $1 to $2 | 10 GB a month free, then $0.015 per GB a month, no download fees. About 18 GB of footage a week (Phase 0 estimate) kept 30 days is about 75 GB, about $1 a month |
| Staging | A second database inside the same database cluster, and a $5 App Platform container | $5.00 | Blueprint wants staging before production. A separate database cluster would add $15.15; sharing the cluster is cheaper but a fault in the cluster hits both |
| **Total** | | **about $33 to $35 a month** | Rented GPU time, models and voice are separate (Phase 0 estimates: about $12 a month of rented time at 52 videos, models and voice a few hundred) |

## Alternatives priced

### Database

| Provider | Plan | Monthly, always on | Restore to a point in time | Notes |
|---|---|---|---|---|
| DigitalOcean | Managed PostgreSQL, 1 GiB, 1 vCPU | $15.15 | Included, last 7 days | Extra storage $0.215 per GiB a month in 10 GiB steps |
| Neon | Launch, pay as you go | about $20 to $21 ($0.106 per compute-hour x 0.25 compute x 730 hours, plus storage at $0.35 per GB a month) | $0.20 per GB a month, up to 7 days | Cheaper only if the database can sleep, which ours cannot |
| Supabase | Pro | $25 without point-in-time restore; $125 with it | $100 a month add-on for 7 days | Pro includes $10 of compute credit; daily backups without the add-on |
| Fly.io | Managed Postgres Basic, 1 GB | $38 | Backups included (point-in-time terms not checked) | |

### Control plane host

| Provider | Size | Monthly | Notes |
|---|---|---|---|
| DigitalOcean App Platform | 1 shared vCPU, 1 GiB | $12.00 | $5 for 512 MiB |
| Fly.io | shared-cpu-1x with 1 GB | about $6.70 ($2.19 base plus $6 per extra GB of RAM) | Cheaper, but a second provider to manage and a public connection to the database |
| Railway | Hobby | $5 including $5 of usage; more if used | Billed by actual memory and CPU; easy to exceed $5 with an always-on program |

### Sign-in

| Provider | Plan | Monthly | Passkeys |
|---|---|---|---|
| Cloudflare Access | Free (up to 50 users) | $0 | Through the identity provider used to sign in (Google) |
| Clerk | Pro | $25 ($20 if paid yearly) | Built in. The free Hobby plan has no passkeys |

Deviation from the blueprint: v2 says "a managed service with passkeys". Cloudflare Access is a managed sign-in gate, but the passkey lives on the Google account, not in CreatorOS. For one owner this is simpler and free; if other people ever need their own accounts, Clerk Pro is the upgrade.

## Not checked

- Whether DigitalOcean's managed PostgreSQL in its Sydney region has the same price. Third-party sources say DigitalOcean prices are the same in every region; not confirmed on DigitalOcean's own page.
- Whether DBOS needs any database extension DigitalOcean does not allow. Phase 1 requirement 4 (rerun the crash kit on the managed database) answers this in the first hour.
- Whether Cloudflare Access's free plan allows tokens for automated callers. Not needed: workers do not go through it.
- Fly.io's point-in-time restore terms.

## What saying yes starts

1. Hamdan creates a DigitalOcean account and a Cloudflare account (or uses existing ones), adds a payment method, and sets billing alerts. Claude never sees passwords or keys; secrets go into each provider's own secret settings.
2. Claude writes the deployment files and the steps; Hamdan clicks create, or grants a scoped API token through the provider's dashboard, his choice.
3. First jobs: rerun the crash kit against the managed database, run the storage tests against a real R2 bucket, then rehearse a restore (a Phase 1 exit test).

Sources: [DigitalOcean managed databases pricing](https://www.digitalocean.com/pricing/managed-databases), [DigitalOcean PostgreSQL features (backups)](https://docs.digitalocean.com/products/databases/postgresql/details/features/), [DigitalOcean App Platform pricing](https://docs.digitalocean.com/products/app-platform/details/pricing/), [Neon pricing](https://neon.com/pricing), [Supabase pricing](https://supabase.com/pricing), [Supabase point-in-time recovery pricing](https://supabase.com/docs/guides/platform/manage-your-usage/point-in-time-recovery), [Fly.io pricing update](https://fly.io/pricing-update/), [Railway plans](https://docs.railway.com/pricing/plans), [Clerk pricing](https://clerk.com/pricing), [Cloudflare Zero Trust plans](https://www.cloudflare.com/plans/sase-zero-trust.md), [Cloudflare R2 pricing](https://developers.cloudflare.com/r2/pricing/).

## What the hosted setup must provide (from Phase 1, 18 Dec 2026)

Hosting is parked until production is proven (Hamdan, 18 Dec, 15:05). When it starts, nothing in the code
changes; the host must give it these:

- **Postgres 16** with `pg_dump`/`pg_restore` 16 next to it (a newer client writes dumps 16 refuses; found on GitHub's runner). Two databases: `creatoros` and `creatoros_dbos`.
- **A database owner role** that owns the schema and can bypass row-level security (superuser on a self-run server). The one sign-in lookup function runs as that owner. The app itself connects as that owner and drops to the restricted `creatoros_app` role inside every transaction.
- **Settings** (names only; values set on the server, never in chat): `CREATOROS_DSN`, `CREATOROS_FILES_DIR` or the S3 settings, `CREATOROS_FILES_SECRET`, `CREATOROS_SESSION_SECRET`, `CREATOROS_OIDC_ISSUER`, `CREATOROS_OIDC_CLIENT_ID`, `CREATOROS_OIDC_CLIENT_SECRET`, `CREATOROS_OIDC_REDIRECT_URI`, `CREATOROS_UPLOAD_STAGING`, and one variable per notification destination (for example `CREATOROS_NTFY_TOPIC`).
- **HTTPS** in front (Caddy), because sign-in cookies are secure-only and the PC upload tool refuses plain http.
- **Scheduled jobs:** nightly `python -m creatoros.backup backup` to a second place, with a monthly restore rehearsal; `notifications.deliver_due` every minute; `workflows report` every 15 minutes; `importer.purge_stale_youtube` daily (30-day YouTube data rule).
- **Disk:** database plus footage staging; uploads are staged in parts before storing, so free space of at least the largest file.
- **Out of the box on day one:** rerun the workflow kill kit, the storage tests against the real bucket, a restore rehearsal, and a three-machine pipeline run (cloud container, home PC, one rented machine at about US$0.10 to 0.30 with approval).

Estimated monthly cost at that point: about AU$7.50 to 15 for one small server (BinaryLane Sydney, 2 GB), plus nothing for the open-source software. Nothing has been bought.
