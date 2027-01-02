# UniFi PDU Controls and UniFi Outlet (untested on hardware)

Two self-written drivers that expose UniFi power outlets (USP PDU Pro, USP Plug) to Control4 as on/off relays.

- `UniFi_PDU_Controls.c4z` (parent; renamed from `UniFi_Controller.c4z`, so an old install needs delete and re-add): logs in, polls outlets, serves children, web view page on binding 5001.
- `UniFi_Outlet.c4z` (child): one relay per outlet, relay proxy on binding 5001, bound to the parent over connection 1.

## Setup

1. On the UniFi console, create a local admin account for Control4. A Viewer role cannot switch outlets.
2. Add a **UniFi PDU Controls** driver. Set Host, Username and Password. Leave Controller Type on Auto.
3. Add one **UniFi Outlet** per outlet. Bind its **UniFi Controller** connection to the parent.
4. Copy the `Device ID:Outlet Index` key for each outlet from the parent's **Discovered Outlets** property, then enter Device ID and Outlet Index on the child.
5. Web view: a page-address change needs a Director reboot. Proxy changes need delete and re-add.

Turning an outlet OFF from the web page asks for confirmation. Opening, refreshing or reconnecting the page never switches anything.

## Power Cycle (child 1.0.11 + parent 1.0.28, UNTESTED on hardware)

The child driver has a **Power Cycle** action (`UO_POWER_CYCLE`, also accepted as `LUA_ACTION` `UO_POWER_CYCLE`). It asks the parent to run the cycle for this outlet key, passing **Power Cycle Delay Seconds** (default 10, range 1-300). The parent owns the timer, the OFF/ON writes and the retries, because it sees every write queued for an outlet. Update parent and child together: child 1.0.10 sends `UO_POWER_CYCLE` and expects parent 1.0.25+ (parent 1.0.24 runs the basic cycle but lacks the ambiguous-OFF, newer-ON retry, persistence and child-destroy handling in 1.0.25; parent 1.0.26 cancels a pending cycle before a TOGGLE that resolves OFF sends its PUT, records whether the OFF was sent, and keeps the five-attempt cap across reloads; parent 1.0.27 inherits that OFF/newer-ON obligation across repeat cycles; parent 1.0.28 starts the delay when the OFF write reports and keeps the five-attempt cap when a repeat fails).

Normal behavior:

- Parent sends OFF, then restore ON after the delay. The delay is measured from when the OFF write reports success or an ambiguous result, so time spent waiting behind other writes does not shorten it. If that reply never arrives before a reload, the saved delay counts from when the OFF PUT was sent. If the timer cannot be re-armed at that point, the parent restores ON at once and reports that the cycle was cut short. If the outlet is already OFF, the OFF write may be skipped, and the restore still runs.
- The parent arms the restore timer before sending OFF. If `C4:SetTimer` fails or returns nil for a new cycle, no OFF is sent and **Power Cycle Status** says the timer was unavailable.
- A failure before the OFF PUT is sent (login failure, device refresh/read failure, missing outlet or missing outlet overrides entry) or a definite HTTP 4xx refusal cancels a new cycle and leaves the outlet unchanged by that command. For a repeat cycle, an earlier pending cycle continues from its original deadline (or after its full delay, if its own OFF had not reported yet) when its OFF may have reached the console or it still owes a newer ON. An earlier cycle that never sent OFF is dropped and reported as not having happened, and one with no restore attempts left gives up visibly.
- Once the OFF PUT has been sent, a failed result is ambiguous unless it is a definite HTTP 4xx refusal: timeouts, transport errors and HTTP 5xx mean the console may have applied the OFF. The parent therefore still runs the restore ON phase after the delay. A falsely failed OFF is harmless because the restore reads the outlet and either writes ON or skips as already ON. In a repeat with an earlier cycle pending, the earlier cycle continues as above instead; if it cannot (its OFF was never sent and no newer-ON retry is pending, or it has no restore attempts left) and the repeat's OFF reply is ambiguous, the repeat cycle itself keeps its restore ON.
- If the restore retry timer cannot be armed after a failed attempt, the parent gives up immediately and reports the timer failure; nothing else is sent.

Cancellation and newer writes:

- **Newer OFF** cancels the pending timer or retry and leaves the outlet OFF. That includes web page OFF (`UI_OUTLET_<n>_OFF`), child OPEN (`UO_COMMAND` OFF), a TOGGLE that resolves to OFF, an explicit cancel without restore, and unbind/unregister. In particular, a page OFF during the delay is not undone by the restore.
- **Newer ON** cancels the delay timer and tries ON right away: web page ON (`UI_OUTLET_<n>_ON`), child CLOSE (`UO_COMMAND` ON), a TOGGLE that resolves to ON, and a property-change restore (`UO_POWER_CYCLE_CANCEL` with `RESTORE=ON`). If that newer ON write fails transiently or ambiguously (including login failure), the parent keeps retrying ON with the same 2, 5, 10, 20 s delays (five attempts total) until ON is confirmed or a newer OFF/cancel replaces it, then gives up visibly. This prevents a newer ON that failed once from leaving the outlet OFF after the cycle had turned it OFF.
- A TOGGLE pauses the pending cycle until its write resolves: an OFF result cancels the restore, an ON result keeps retrying as above, and a failure before a definite result is treated as a retryable ON obligation because the outlet may already be OFF. The toggle's write job cancels the cycle as soon as the device refresh resolves its direction to OFF, before the toggle PUT is sent, so a reload while that PUT is in flight cannot restore the outlet ON. If a reload happens before the direction is known, or during an ON toggle, the saved cycle still restores ON (the non-idempotent toggle is not replayed); an outlet can therefore stay OFF only if the cancel was persisted and the toggle's OFF PUT never reached the console.
- A write for a different outlet key does not cancel this cycle or its retries.
- Unbind (`UO_UNREGISTER` or parent binding change) and an explicit cancel without restore cancel the pending restore and leave the outlet OFF. Child driver destroy (`OnDriverDestroyed`) sends **no** cancel, because Director may call it on a child driver update or shutdown while the parent's persisted restore should keep running.
- Changing the child's Device ID or Outlet Index cancels the cycle for the old key and asks the parent to write ON to the old outlet right away when the parent is still bound, using the same retrying ON path, then registers the new outlet. If the parent is not bound at that moment or every ON attempt fails, the old outlet can stay OFF.

Parent reload, Director restart and persistence:

- Pending cycles (initial delay, restore retries, and a newer-ON retry) and **Power Cycle Status** are saved with `C4:PersistSetValue` and read with `C4:PersistGetValue`. Each cycle records whether its OFF was sent (`offSent`, set just before the OFF PUT or when the OFF is skipped because the outlet is already OFF). A repeat Power Cycle inherits `offSent` (and a pending newer-ON obligation) from the cycle it replaces, so reloading before the repeat's OFF is sent still restores ON when any replaced cycle may have turned the outlet OFF. On a parent driver reload or Director restart, `OnDriverLateInit` resumes each pending cycle using the remaining wall-clock deadline (elapsed time is subtracted; an overdue restore runs promptly) only when its OFF may have reached the console; a cycle saved in phase `off` without `offSent` is cancelled and reports that the power cycle did not happen. A newer-ON retry (`newer = true`) is always kept. The attempt count is preserved and a restore attempt in flight at reload still counts, so a restore never exceeds five attempts in total across reloads; if the fifth attempt was in flight at reload, the cycle gives up visibly instead of sending a sixth.
- A recorded give-up survives reload: `OnDriverLateInit` restores the saved **Power Cycle Status** instead of resetting it to `Idle`, so a give-up is not replaced by `Idle` on load (`Idle` appears only on a fresh install with no saved status). Persistence writes stay off until that restore has read the persisted values.
- `OnDriverDestroyed` cancels live timers and queued writes but deliberately leaves persisted cycles and status in place for the next load.
- Persistence depends on Director retaining those persisted values. If the parent driver is deleted and re-added, Director does not preserve the persisted values, persistence fails, or the driver never loads again, a pending restore is lost and the outlet can stay OFF.

Restore retries, status and giving up:

- A restore ON (or newer ON) that fails is retried with delays of 2, 5, 10 and 20 seconds: five attempts in total. Failures include HTTP errors, transport errors, login failures, missing outlets, refused partial updates and ambiguous PUT replies. A successful ON write, or the console already reporting/being set ON, confirms the restore and finishes the cycle.
- Progress and failure are kept in the parent's read-only **Power Cycle Status** property. While retrying it shows the failed attempt and next retry; on success it shows `Power cycle complete: <key> is ON` (or the newer command's success text); when giving up it shows `Power cycle restore FAILED for <key> after 5 attempts: <reason>` and also sets **Connection Status** to that failure (the next poll or command replaces Connection Status, but Power Cycle Status keeps the latest message).
- **Power Cycle Status is one shared property for every outlet of the parent.** A later cycle, cancel, unbind or property-change restore on another outlet overwrites an earlier outlet's message, including a give-up. There is no per-outlet history property.
- The outlet can stay OFF after a power cycle in these cases: all five restore/newer-ON attempts fail or a retry timer cannot be armed (for example an outage or refusal lasting through the retry window of about 37 s of waits plus request time, or a refused PUT); the newest command asked for OFF or an explicit cancel/unbind/unregister cancelled the cycle; the parent was reloaded after a TOGGLE resolved OFF (its cancellation was persisted before the PUT) but before that toggle's OFF PUT reached the console (the toggle is not replayed, so an outlet the toggle left OFF or one left OFF by the cycle stays OFF); the parent was not bound when a property-change restore was sent or that restore gave up; the parent driver was deleted/re-added, persistence was unavailable or persisted values were not retained across a restart; or a newer ON failed all retries. It does not stay OFF when the console is reachable and a restore/newer ON succeeds. Do not power-cycle an outlet that powers the UniFi console, or a switch between it and Control4: the restore ON cannot arrive while they are down.
- A failure before the OFF PUT or a definite 4xx refusal does not leave the outlet newly OFF: the outlet is unchanged by that command (it stays in its previous state). If an outlet was already OFF, it stays OFF until a later restore.

Console-side changes:

- Changes made directly on the UniFi console during the delay are not detected by the cycle and do not cancel it. A console-side OFF during the delay is overridden when the restore ON runs and sends ON. A console-side ON during the delay satisfies the restore: the parent sees it already ON and sends no extra ON write. The same applies during retry waits: a console-side ON is accepted as already ON, while a console-side OFF may be overridden by the next retry ON. `Outlet State` and `OutletState` still follow the parent's next `UO_STATUS`, not the action.

## Known gaps

- Child drop-downs are typed fields, not drop-downs. The dynamic list-fill call is not verified in this repo.

## Unverified assumptions (check on first real run; raw responses are logged at Debug level)

- Login: `POST /api/auth/login` (UniFi OS) with fallback `POST /api/login` (legacy). Session comes from `Set-Cookie` (every cookie in it is kept since 1.0.16; TOKEN / unifises on older consoles), CSRF from `X-CSRF-Token` or `X-Updated-CSRF-Token`.
- Read: `GET /proxy/network/api/s/<site>/stat/device` (legacy without the prefix). Power devices are detected by `outlet_table` / `outlet_overrides` entries or model USPPDUP / USPPLUG.
- Outlet state from `relay_state`. Names from `outlet_overrides` then `outlet_table`. USP Plug fallback: index 1 from top-level `relay_state` when no outlet arrays exist.
- Write: `PUT /proxy/network/api/s/<site>/rest/device/<_id>` with the full `outlet_overrides` array, only the target `relay_state` changed. Refused if the target index is missing from `outlet_overrides`. Since parent 1.0.20 a command is skipped as "already ON/OFF" only when `outlet_table` and `outlet_overrides` both agree, because the reported state may lag a change (assumed, not measured). Since 1.0.23 a reported `false` is kept (the setting is shown only when no state is reported), and Toggle inverts the state shown. Within 60 s of the driver's own successful write to that outlet, Toggle inverts the setting instead, so two quick Toggles still end where they started. Parent 1.0.24 adds the read-only `Power Cycle Status` property and uses the existing full-array PUT for cycle OFF/ON writes and retries; 1.0.25 adds ambiguous-OFF handling, newer-ON retries, persistence via `C4:PersistSetValue`/`C4:PersistGetValue` and resume in `OnDriverLateInit`; 1.0.26 cancels a pending cycle before a TOGGLE that resolves OFF sends its PUT, persists an `offSent` flag so an unsent OFF is never reported complete, and keeps the five-attempt cap across reloads; 1.0.27 makes repeat Power Cycles inherit the OFF/newer-ON obligation and keeps an ambiguous repeat OFF's own restore when the earlier cycle never sent OFF; 1.0.28 starts the delay when the OFF write reports and keeps the five-attempt cap when a repeat fails. The retry schedule (2, 5, 10, 20 s; five attempts), 4xx-vs-ambiguous classification and persistence across a real Director restart are untested against real hardware/console failures. Since parent 1.0.29 a `UO_COMMAND` with a missing, empty, lower-case, padded or unknown ACTION is logged and dropped without a write; only exact `ON`, `OFF`, `TOGGLE`, `CLOSE` and `OPEN` are accepted.
- `C4:urlPut` exists with the same signature as `C4:urlPost` plus the 6th options argument (confirmed from the Snap One drivers-common-public `url.lua`).
- TLS: the UniFi console ships with a self-signed certificate that Control4 cannot verify against a CA. With "Verify Certificate" Off (default) the controller's calls (login, poll, outlet PUT) pass `{ ssl_verifypeer = 0, ssl_verifyhost = 0 }`, so a LAN man-in-the-middle can read the admin password. Only this controller's HTTPS calls use it. The key names are curl-style and unverified on OS 3.4.
- "Verify Certificate" On (1.0.21) passes `ssl_verify_peer`, `ssl_verify_host` (names from Snap One's generic_http sample) and the curl spellings, all on. It needs (1) a certificate on the console from a CA the controller trusts, for a DNS name that resolves to the console, and (2) that name in Host. Renew it before it expires, or login stops. Test first with the self-signed certificate still in place: with On, login **must fail**. If it succeeds, OS 3.4 ignores these options and nothing is verified. UNTESTED on a controller.
- Relay proxy: CLOSE = ON, OPEN = OFF, notifications CLOSED = ON and OPENED = OFF.

## Login failures (parent 1.0.15)

A failed login sets Connection Status to `Login failed: <attempt> HTTP <code>; ... (check host, admin account, Controller Type)`. Read the code: 401 = wrong user or password (or an account that needs MFA); 403 = blocked or locked out; 429 = too many login attempts; 404 = wrong endpoint for that Controller Type; 0 with a text = no connection or a TLS error; `HTTP 200 but no session cookie` = the console answered but sent no TOKEN or unifises cookie.

### Login answers 200 but no session (parent 1.0.16)

UniFi OS 6.1.7 answered the login with HTTP 200 and the driver found no TOKEN, unifises or csrf_token cookie in it. The exact reply has not been captured yet, so the cause is not proven. 1.0.16 keeps every cookie from the `Set-Cookie` header (string, table, or several folded into one string), then retries the login once with Control4's cookie jar (`cookies_enable`, read with `C4:urlGetCookies()`; shape from drivers-common-public `url.lua`, unverified on a Director). If a 200 still gives no session, Log Mode On writes one line (values never logged):

`[UniFi] login unifi_os HTTP 200 but no session: headers=[...] cookies=[...] body=<n> bytes keys=[...]`

Read it: `headers` lists the response header names (`set-cookie[2]` = a table of 2), `cookies` the cookie names found, `keys` the top-level keys of the JSON body. No `set-cookie` in `headers` means the console sent none or Control4 did not pass it on. A token in `keys` means the session moved to the body.

## Re-login

On HTTP 401 or 403 the driver logs in once and retries the request.

Each login owns a 20 s watchdog. Since parent 1.0.17 the watchdog is cancelled when the login finishes, and a new login cancels the one before it. Before 1.0.17 a successful login left its timer armed, so a later re-login could be failed a few seconds in with a false `Login timed out: no response from ...` even though the console had answered earlier. A login that really gets no response still fails after 20 s.

## API deadlines and login generations (parent 1.0.29)

Since parent 1.0.29 every controller API request (device read, optional client list, outlet PUT) owns a 20 s timer and a per-request done flag. If no reply arrives in 20 s the request is abandoned: since 1.0.29 it first calls `C4:urlCancel(ticket)` with the ticket returned by `C4:urlGet`/`urlPost`/`urlPut` when the runtime provides `urlCancel` (DriverWorks 2.7+; skipped safely if absent) and then fails its own callback, so the cancelled transfer does not need to call back. A command reports `Command failed: ... request timed out after 20 s` in Connection Status, the write queue is released so the next queued command proceeds, and a failed poll sets `Online` to 0. A reply that arrives later is ignored, including its session headers, so an abandoned write cannot complete twice or overwrite newer state. A timed-out PUT is ambiguous because the console may still have applied it; the next poll reconciles the outlet state. Each login still has its own watchdog described under Re-login.

Each login's HTTP callback and its fallback and cookie-jar try-chain continuations belong to that login's sequence. A response that arrives after the login timed out, was superseded by a newer login, or was cancelled by a change to Host, Port, Username, Password, Site, Controller Type or Verify Certificate, or by a driver destroy, is ignored: it cannot write cookies, mode or `Connection Status`, send another login request, or resolve the current login's waiters. Changing one of those properties while a login is in flight cancels it (`Login cancelled: settings changed`) and keeps its waiters, so the 2 s poll logs in again with the new settings and resolves them; a driver destroy drops the waiters. Since 1.0.29 a property change also cancels every in-flight controller API request (calling `urlCancel` for its transfer and settling its callback with `settings changed`), so a late reply cannot capture session headers or leave the write queue blocked. Since 1.0.29 a settings generation is bumped before any cancellation. Device refreshes and writes capture it, so an optional `/rest/user` fetch cancelled by the change fails the refresh and affected write with `settings changed` instead of continuing with old device data: no PUT is built from the old console (a command reports `Command failed: device read failed (settings changed)`, or `PUT settings changed` when a 401/403 retry is rejected), the write queue advances, and a poll does not publish `Connected` or `Online=1` from old data. A 401/403 re-login waiter keeps the generation its request started with and fails with `settings changed` after a Site or Host change instead of resending the old path or body. The in-flight login is cancelled before API invalidation callbacks run, so a queued write that advances during invalidation starts one fresh login for the new settings instead of having it cancelled immediately. A queued write that has not read devices yet may run under the new settings. Driver destroy cancels in-flight API transfers and their timers (and poll/login timers) and ignores later API replies.

## Password field is not masked

The controller driver's Password property is a plain STRING. Composer in this environment crashes on `<type>PASSWORD</type>` (the Moen drivers carry the same finding), so the value shows in clear text in Composer. Use a dedicated local UniFi admin account with a password used nowhere else.

## Director variables (parent 1.0.14, child 1.0.5; UNTESTED on a real Director)

Both drivers publish outlet state as Director variables on their own items, so readers that poll driver items (the c4-bridge event feed) see outlet changes. Each variable is written only when its value changes. Values are not reset on driver init.

Parent (UniFi PDU Controls):

| Variable | Type | Values |
|---|---|---|
| `Online` | BOOL | 1 after a poll whose login and device read succeed, 0 when either fails |
| `Outlet_<mac>_<index>` | BOOL | 1 = relay on, 0 = off |

`<mac>` is the MAC of the PDU or plug in lower-case hex without colons (the controller device id when the device has no MAC), and `<index>` is the outlet index. The name does not change when an outlet is renamed, reordered or added. Each outlet variable is created the first time the outlet is read, and it keeps its last value when a poll fails (check `Online`). Power draw is not published, because it changes on every poll; UniFi Poller already records it.

`UI_STATE` (the web page snapshot) is now rewritten only when its content changes. Before 1.0.14 its `seq` counter changed it on every poll, which made one large event every 30 s for variable readers. The page still gets every snapshot through `SendDataToUI`.

Child (UniFi Outlet): `OutletState` (STRING: on, off, unknown), set when `UO_STATUS` arrives from the parent. `unknown` means the parent does not see this outlet.

## Binding changes (child 1.0.7, parent 1.0.19)

The child registers with its parent on bind, rebind and driver start. On unbind, or a rebind straight to another controller, it sends `UO_UNREGISTER` to the old parent, which drops it from its child list and stops sending `UO_STATUS`. The child ignores `UO_STATUS` while unbound, and ignores one whose `PARENT_ID` is not the bound parent. A stale parent therefore cannot overwrite `Outlet State` / `OutletState`.

On the parent side, `OnBindingChanged` for connection 1 sends `UO_REFRESH` when a child binds so it registers immediately, and removes the child from `g_children` on unbind even if `UO_UNREGISTER` was dropped. On each successful poll, the parent checks `C4:GetBoundConsumerDevices` on connection 1 and sends `UO_REFRESH` to any bound child missing from `g_children`, so a parent reload or dropped `UO_REGISTER` recovers automatically without sending a temporary `UNKNOWN` status before the first poll completes.
