# Required terminal integration lanes

The public plugin workflow uses `UT_TEST_CP_LANE=public`. Only tests whose
resolved fixture closure includes `cp_service`, or which explicitly carry
`cp_integration`, are deselected there. They are not skipped or replaced.
Every collection prints its exact real-CP node inventory. Public green is NOT
full integration qualification.

Before landing a change to these tests or terminal authority paths, a trusted
worker must run the same immutable mods head and pinned public core with:

    UT_TEST_CP_LANE=trusted-private UT_TEST_CP_SOURCE=/absolute/owned/cp \
      scripts/test-all --exact -k plugins/user-terminal --hermes-core /absolute/pinned/core \
      --json private-results.json --output-dir private-logs

The CP checkout must be an authenticated, clean immutable revision of the genuine
private CP source, with its own locked environment. PostgreSQL server tools must
be installed. The fixture starts a fresh authenticated loopback CP and disposable
PostgreSQL cluster, checks database identity, disables reapers/models, and closes
both at fixture teardown. Missing source or tools remains an error in this lane.
Never provide private source, repository credentials, or service credentials to a
public pull-request workflow, and never point these tests at a live database.

Retain exact mods/core/CP revisions, interpreter version, command, timestamps,
complete raw logs, result JSON, hashes and the CP-INTEGRATION node inventory in
the implementation card's verified attachments. The public and private inventories
must be disjoint and their union must equal `UT_TEST_CP_LANE=all` collection.
The private lane must collect a nonempty inventory and pass every selected test;
public CI plus required private evidence and independent exact-head review are
all landing prerequisites. A public-lane green alone is not approval to merge.
Do not label unexecuted private tests as public failures or as passed integration.
`UT_TEST_CP_LANE=all` retains the original unsplit execution for full-worker
qualification with the same real source and infrastructure.

Selector controls in `tests/test_cp_test_lane.py` prove only partition semantics,
indirect fixture classification and fail-closed invalid lane selection. They do
not prove CP authority behavior. Existing real `cp_fixture.py` tests remain the
authority/wire evidence; no synthetic server replaces them.
