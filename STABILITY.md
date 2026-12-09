# Stability baseline

Original scope: repair and verify the existing 68 tools, not add new CAD operation families. The later explicit-coordinate/contract layer adds eight convenience tools (76 total), described in `EXPLICIT_GEOMETRY.md`.

## Fixed

- Closed-document handles are pruned even without prior topology invalidation. Application-root navigation records document ownership, including `IPartDocument`.
- Generic gets inspect invocation kinds before getattr, preventing accidental API5 zero-argument method execution. Lifecycle deny checks are case-insensitive.
- Lost COM sessions clear handles/edit state without replaying mutations. `status` can reconnect; other operations report connection loss and require explicit recovery.
- Managed sketch edits block document switching, save/close, checkpoints and feature construction. EndEdit releases edit-context handles. Shutdown attempts EndEdit without saving/discarding user work.
- Worker shutdown is idempotent; submissions after shutdown fail explicitly. Logging failures cannot turn completed CAD actions into retries.
- Numeric/boolean inputs, dimensions, vectors, filters and batch output paths are validated before their first relevant mutation. Rotation edits preserve the existing angle if only direction changes.
- Fragment reading/raster export no longer assumes LayoutSheets exists. Reading sheet format does not Update or mark a drawing changed.
- Model-view lookup restores drawing activation and closes only temporary documents it opened. Invalid lookup does not allocate a view first; failed new-view construction attempts cleanup.
- Camera uses a dedicated user projection because built-in projection placements are read-only. Standard orientations are preserved; prior server-owned camera projections are replaced.
- Parasolid uses official `format_XT`, not nonexistent `format_PARASOLID`.
- Component orientation uses `InitByMatrix3D` with SAFEARRAY(double), not successive SetVector calls (which rotate the entire basis). Origins/axes are read back and tested after save/reopen.
- PDF/raster/neutral/DXF exports use private sibling staging files. Failed converters cannot return success based on an older output; existing files remain protected by default.
- Save checks extension, file size, association and Changed flag. Parameter edits propagate rebuild failures. Failed new-feature construction attempts cleanup of only its newly allocated feature.

## Regression gate

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe tests/smoke_extended.py
.\.venv\Scripts\python.exe tests/smoke_stability.py
.\.venv\Scripts\python.exe tests/smoke_stages.py
.\.venv\Scripts\python.exe tests/smoke_interference.py
.\.venv\Scripts\python.exe tests/smoke_code_mode.py
```

Run live suites sequentially: they share one KOMPAS instance and must not compete for its active document. Unit tests use mocks and can run independently. Currently **56 unit tests pass**.

`smoke_extended.py`: analytic plate/cylinder volumes, chamfer, parameters, native tree, stale topology, checkpoints, multi-view feedback, associative drawing, STEP/STL/PDF/raster and linked assembly.

`smoke_stability.py`: legacy 2D/DXF, fragment JPEG/readback, save/close guards, fillet radius edits, sketch-on-face, edit-state blocking, partial sketch errors, generic schema/read/set/batch/release, camera, IGES/Parasolid, partial-angle preservation, cut rotation, every supported dimension kind/orientation, lookup-document leaks, read-only sheet, component matrix roundtrip, selection and special-document creation/closure.

Both suites produce unique report directories. `passed.json` is written only after the entire suite completes. PASS lines without this marker may belong to failed/interrupted runs.

Complete strengthened stability run: `artifacts/stability-20261001-205308-381115/report.json` (component axes readback and save/reopen included).

Complete extended run: `artifacts/extended-20261001-205505-509013/report.json`. Combined coverage: **188 MCP calls and all 68 published tool names**, counting intentionally denied script execution. This does not imply all parameter combinations or every generic native API route are covered.

## Boundaries

A passing suite is not proof of indefinite uptime or all native parameter combinations. External application termination, license restrictions, degenerate kernel geometry and renderer behavior remain outside server guarantees.

There is no hard cancellation of COM, automatic mutation replay, automatic user-document save or guaranteed transaction rollback. RPC-loss reset is mock-tested; native termination is not intentionally induced while user work might be open. One externally interrupted run remains recorded as incomplete.

Generic access is not a sandbox or certification of every SDK interface. All tools report failures as protocol `isError=true` with structured `success=false` JSON; clients/tests may check either.

Checkpoints still use separate SaveAs working copies, without external dependency snapshots. Logs require external rotation. Neutral export fidelity and manufacturing approval are not certified.

See `COVERAGE.md` for CAD workflow coverage. Keep these regressions as the gate before further expansion.

## Explicit-coordinate verification, 2026-10-02

The eight convenience tools and stricter constructive-result contracts are described in `EXPLICIT_GEOMETRY.md`. Unit total is 56, including coordinate/projection matrices, contour intersections, bounds and cleanup-failure reporting.

During verification two broader runs encountered native application failures (drawing close and later standard-view creation). Windows Application Error/.NET Runtime entries recorded `kStudy.Exe` v25.0.0.2735 failures in `ucrtbase.dll` (0xc0000409, 00:03:21) and `VCRUNTIME140.dll` (0xc0000005 / 0xc000041d, 00:20:57 / 00:21:26). These are failed runs, not successful regressions. The native root cause is not established and is not claimed fixed by this server.

Drawing lookup now reads only body bounds instead of unrelated mass/inertia calculations, and errors include `cad_stage` to identify failing native phases. A later isolated stability suite completed (`artifacts/stability-20261002-002455-569526/`). Native process-crash risk remains: successful reruns are evidence for exercised paths, not proof of indefinite KOMPAS uptime. CAD mutations are never replayed automatically after a lost session.

Final completed verification on the revised code: stability `20261002-002455-569526`, extended `20261002-002703-925074`, explicit geometry `20261002-002758-715784`. All three have `passed.json`; together **271 calls / all 76 exposed tool names**. The explicit recipe includes rejected detached material, metric-restoring cleanup, targeted/bilateral through-cuts, bracket reconstruction and correct drawing orientation after save/reopen.

## KOMPAS Undo probe and change stages, 2026-11-09

A live probe in a new part document established: every COM sketch/feature creation is its own KOMPAS Undo record, and `IDocumentFrame.ExecuteKompasCommand(ksCMEditUndo=57643)` / `ksCMEditRedo=57644` remove/restore them. `IKompasDocument3D.UndoContainer=True` groups records, but our extrusion contract failed inside the group because metrics did not change until the container closed. Closing the probe document afterwards crashed `kStudy.exe` (0xc0000005 / 0xc000041d in `VCRUNTIME140.dll`), taking unrelated open user documents with it.

Therefore change stages do NOT use Undo: `change_abort` deletes appended features and restores recorded parameter edits, then verifies body count/volume/bounds. Do not run Undo/UndoContainer experiments while user documents are open. Stage regression: `tests/smoke_stages.py` (`artifacts/stages-20261109-225026-520901/`, `passed.json`). The other suites were rerun on this code with `passed.json`: explicit `20261109-225109-152635`, extended `20261109-225231-738790`, stability `20261109-225325-703021`. Unit total: 79.

## Interference, session lock and API5 late binding, 2026-12-09

`check_interference`, the cross-process `SessionLock` and `instance_notice` were added. While verifying them, every live suite failed: a makepy module for kAPI5 had appeared in `gen_py` (created 2026-11-25 by another pywin32 tool), so pywin32 wrapped returned API5 objects in typed classes (`ksGetApplication7` became a method; `GetSideParam` failed with 0x80020005 type mismatch). `keep_api5_late_bound()` now forgets that typelib in-process before connecting; the disk cache is untouched. All five suites then completed with `passed.json`: interference `20261209-101022-757020`, stages `20261209-101036-802883`, explicit `20261209-101107-662507`, extended `20261209-101228-590910`, stability `20261209-101319-596705`. Unit total: 86.

## Code mode, 2026-12-09

`run_code`/`code_api` (`code_mode.py`) added. Six suites completed with `passed.json` on this code: code mode `20261209-103155-099073`, interference `20261209-103224-650286`, stages `20261209-103239-470758`, explicit `20261209-103316-116381`, extended `20261209-103432-451370`, stability `20261209-103522-645301`. Code mode restricts builtins but is not a sandbox; the server keeps it opt-in via `KOMPAS_ALLOW_CODE=1`, which the committed `.mcp.json` sets.

The core toolset (24 listed tools, the rest reachable only through `run_code`) was then verified: unit total 102; code mode `20261209-103946-041025` (asserts the 24-tool listing and builds through unlisted `sketch3d`/`find_faces`), interference `20261209-104006-284935`, stages `20261209-104021-319970`, explicit `20261209-104052-792179`, extended `20261209-104209-664343`, stability `20261209-104258-566292`.

## Temporary quarter-cut drawing workflow: not completed

Later manual work on the slider exposed another boundary: an associative-view rebuild can affect sibling views using the same model. Closing an unsaved source document and reopening its path did not reliably evict the modified model retained by the open drawing. Treat this as shared native in-memory state, not proof that the file was saved.

Native `IKompasDocument2D1.DestroyObjects(view)` returned true and changed view type from associative to ordinary, but the attempted sequence did not retain the desired quarter-cut geometry after model restoration. This is NOT a certified cutaway workflow; do not advertise it as implemented or infer success from those return values alone. Temporary sketch/cut features were explicitly removed, original model volume restored and its on-disk hash verified unchanged. The cutaway drawing was not published as a completed result.
