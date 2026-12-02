# MyClassHub API

Contract shared by the backend and the Android app (owner and admin screens). JSON, camelCase, UTF-8.

- Base path `/v1`. Health: `GET /health` -> `{ "ok": true, "db": true }`. Docs: `/docs` (off in production).
- Ids are UUID strings. Dates `YYYY-MM-DD`, timestamps ISO-8601 UTC. **Money is whole rupees (int).**
- Errors: `{ "error": { "code": "snake_case", "message": "Readable text" } }` with 400 / 401 / 403 / 404 / 409 / 422 / 429.
- Lists: `{ "items": [...], "total": n }`. `?q=` searches, `?limit=` (default 50, max 200) and `?offset=` page.
- Owner calls send `Authorization: Bearer <Clerk session token>`. An owner only ever sees their own data; anything
  else is 404 (never 403), so ids can't be probed.

## Auth (Clerk) and account setup
Owners sign up and sign in with **Clerk** in the app (email code). Clerk creates the account; there is no OTP or
password endpoint here. Every owner call sends the Clerk **session token** as `Authorization: Bearer <token>`.

The backend verifies it offline with Clerk's public JWKS (`CLERK_ISSUER/.well-known/jwks.json`, cached): RS256 only,
`iss` = `CLERK_ISSUER`, `exp` / `nbf` with 30 s leeway, `sub` = Clerk user id. No Clerk secret key is used. The first
valid call creates the `users` row (race-safe). A deactivated user gets 403 `account_disabled`.

`User {id, clerkId, email|null, name|null, phone|null, city|null, profileComplete, createdAt}`
- `GET /me` -> `User` (401 without a valid token). `PATCH /me {name?, phone?, city?, email?}` -> `User`
- `POST /me/complete-profile` -> `{user, business}`; once only (409 `already_complete` after that):
  `{name, phone, city?, email?, business:{name, category?}, group?:{name, timing, monthlyFee}, withSampleData: bool}`
- `DELETE /me` -> 204, deletes this owner's data here (not the Clerk account)

Until the profile is complete, every other owner call answers 403 `profile_incomplete`. Phones are normalised to E.164
(a bare 10-digit number is +91). `phone` and `email` are what the owner typed (not verified here).

## Businesses
`Business {id, name, category|null, memberCount, groupCount, hasSampleData, createdAt}`
- `GET /businesses`, `POST /businesses {name, category?}`, `PATCH /businesses/{id} {name?, category?}`, `DELETE /businesses/{id}` (and everything in it)
- `DELETE /businesses/{id}/sample-data` -> `{deleted:n}`: removes only rows that were seeded (`isSample`)
- `GET /businesses/{id}/dashboard?month=YYYY-MM` (default: all time totals) ->
  `{collected, outstanding, expenses, profit, memberCount, groupCount, dueMemberCount}`; `profit = collected - expenses`

Setting up with `withSampleData: true` (the app's default) fills the first business with sample data, so no screen is empty.

## Groups
`Group {id, businessId, name, timing, monthlyFee, memberCount, isSample}`
- `GET|POST /businesses/{bid}/groups` (`{name, timing, monthlyFee}`), `PATCH|DELETE /groups/{id}` (members stay, without a group)

## Members
`Member {id, businessId, groupId|null, groupName|null, name, initials, phone, monthlyFee, joinedOn, outstanding, hasDue, isSample}`
- `GET /businesses/{bid}/members?q=&groupId=&status=due|paid`, `POST /businesses/{bid}/members {name, phone, groupId?, monthlyFee, joinedOn?}`
- `GET|PATCH|DELETE /members/{id}` (delete removes their invoices, payments and reminders)
- `GET /members/{id}/fee-status` -> `{member, monthlyFee, outstanding, lastPaymentOn|null, nextDueOn, invoices:[Invoice]}`

## Invoices and payments
`Invoice {id, memberId, period:"2026-12", label:"December 2026", amount, paidAmount, status:"paid"|"partial"|"due", dueOn, paidOn|null}`
`Payment {id, memberId, memberName, amount, method:"cash"|"upi"|"card"|"bank", note|null, paidOn, isSample}`
- `GET /members/{id}/invoices` (newest first), `GET /members/{id}/payments`, `GET /businesses/{bid}/payments`
- `POST /members/{id}/payments {amount, method, note?, paidOn?, idempotencyKey}` -> `{payment, outstanding}`.
  Pays the oldest unpaid invoices first; more than is owed -> 409 `overpayment`. Same key twice = same payment.
- `DELETE /payments/{id}` -> 204, the invoices it paid become due again
- `GET /members/{id}/statement.pdf` -> PDF bill and history

## Reminders
- `POST /members/{id}/reminders/preview {channel:"whatsapp"|"sms"}` -> `{message}`
- `POST /members/{id}/reminders {channel, message}` -> `{id, channel, message, createdAt, link}`. The server records it;
  `link` (`https://wa.me/...` or `sms:...`) opens WhatsApp / SMS on the owner's phone, which does the sending.
- `GET /members/{id}/reminders`

## Expenses
`Expense {id, businessId, spentOn:"Rent" (what it was for), amount, date, notes|null, isSample}`
- `GET /businesses/{bid}/expenses?from=&to=&q=` -> `{items, total, sum}`, `POST`, `PATCH|DELETE /expenses/{id}`

## Admin (`/v1/admin`, separate login, accounts in the `admins` table)
- `POST /admin/login {username, password}` -> `{token, expiresInSec, admin:{id, username, mustChangePassword}}`.
  5 wrong tries lock that username for 15 minutes. `POST /admin/logout`, `GET /admin/me`,
  `POST /admin/password {current, new}` -> 204 (min 10 chars; ends other sessions; wrong `current` is 403 `invalid_credentials`).
  While `mustChangePassword` is true every other admin call answers 403 `must_change_password`
- `GET /admin/stats` -> `{users, businesses, groups, members, invoices, payments, expenses, reminders, collected, outstanding, sampleRows}`
- Resources: `users businesses groups members invoices payments expenses reminders`. Same five calls for each:
  - `GET /admin/{resource}?q=&limit=&offset=&sort=-createdAt&parentId=` -> `{items, total}` (rows add owner / business names)
  - `GET /admin/{resource}/{id}` -> `{item, deletes:{members:3, payments:7,...}}` (what a delete would remove)
  - `PATCH /admin/{resource}/{id}` with that resource's editable fields (`users`: `{name?, active?}`; inactive can't log in)
  - `DELETE /admin/{resource}/{id}` -> `{deleted:{...}}`
  - `POST /admin/{resource}/bulk-delete {ids:[...]}` (max 200) -> `{deleted:{...}}`
- `POST /admin/sample-data` (re)creates the demo owner's data, `DELETE /admin/sample-data` removes every sample row
- Admins live in the DB and there can be many. `username` is an email, matched case-insensitively.
  `Admin {id, username, name|null, active, mustChangePassword, lastLoginAt|null, createdAt}`
  - `GET /admin/admins` -> `{items:[Admin], total}`
  - `POST /admin/admins {email, name?, temporaryPassword?}` -> 201 `Admin` + `temporaryPassword` (generated when missing; returned
    this ONCE, `mustChangePassword` is true). 409 `already_admin`
  - `POST /admin/users/{id}/grant-admin` -> same answer, uses that owner's email. 409 `already_admin`, 422 `no_email`
  - `PATCH /admin/admins/{id} {active?, name?}` -> `Admin`; `DELETE /admin/admins/{id}` -> 204. Both end that admin's sessions
    at once (PATCH only when deactivating); never yourself (409 `cannot_change_self`) or the last active admin (409 `last_admin`)
  - `POST /admin/admins/{id}/reset-password` -> `Admin` + a new `temporaryPassword` (once), ends that admin's sessions. Your own
    password is changed with `POST /admin/password` (409 `cannot_change_self` here)
- `GET /admin/audit?limit=&offset=` -> every admin change: `{at, admin, action, resource, resourceId, details}`

Admin tokens are opaque, stored hashed, last 8 hours, and are not owner tokens (and vice versa).
The admin screens live in the Android app (Owner | Admin switch on the login screen).

## Details (added by the backend; nothing above changes)
- Creating (`POST` of a business, group, member, payment, expense, reminder, admin, and `complete-profile`) answers 201; every
  `PATCH` answers 200 with the updated object; owner `DELETE`s and `POST /admin/logout` answer 204 with no body.
- `PATCH` changes only the fields you send. An explicit `null` clears `groupId`, `note`, `notes`, `category`, `city`, `email` and an
  admin's `name`; for other fields null means "not sent".
- Error codes: `validation_error` 422, `unauthorized` 401 (missing / expired / wrong token: get a fresh Clerk token or log in again),
  `account_disabled` / `profile_incomplete` 403, `not_found` 404, `conflict` / `overpayment` / `already_complete` 409,
  `rate_limited` / `admin_locked` 429 (with `Retry-After`), `invalid_credentials` 401 (admin login), `too_large` 413,
  `auth_unavailable` / `database_unavailable` 503 (try again).
- Billing: one invoice per member per month, due on the 5th (or `joinedOn` if later). It starts in the month the member is added
  (or `joinedOn`'s month if that is in the future) and continues automatically. Changing `monthlyFee` also changes this month's
  invoice when nothing has been paid on it yet.
- `dashboard?month=`: `collected` / `expenses` are the money dated in that month, `outstanding` / `dueMemberCount` are about that
  month's invoices; `memberCount` / `groupCount` are always the totals.
- Payments, invoices and reminders added to a sample member are sample rows too, so clearing sample data leaves nothing half-deleted.
- Admin rows have the owner-API fields plus `createdAt`, `isSample` and: businesses `ownerId ownerName ownerPhone`; groups, expenses
  `businessName ownerId ownerName`; members `businessName ownerId ownerName`; invoices, payments, reminders `memberName businessId
  businessName ownerId ownerName`; users `active isAdmin businessCount memberCount`. `ownerName` is null until the owner sets one.
- Admin editable fields: users `name active`; businesses `name category`; groups `name timing monthlyFee`; members `name phone
  groupId monthlyFee joinedOn`; invoices `amount dueOn`; payments `amount method note paidOn`; expenses `spentOn amount date notes`;
  reminders `message`. Other fields are a 422.
- Admin `sort` takes any field of the row that is a column (`name`, `-createdAt`, `amount`, `ownerName`...). `parentId` is any
  ancestor id: user, business, group or member. Deletes are 200 with `{deleted}`.
- `deletes` / `deleted` include the row itself (`{"businesses":1,"groups":4,"members":18,...}`); zero counts are left out.
- `POST /admin/sample-data` -> `{created:{...}}`, `DELETE /admin/sample-data` -> `{deleted:{...}}`; businesses and users stay.
