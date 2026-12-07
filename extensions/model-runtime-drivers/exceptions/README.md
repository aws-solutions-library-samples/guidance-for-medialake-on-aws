# Extending the runtime capability policy

The capability policy (`backend/src/models/runtime/capability_policy.py`)
decides which drivers a serving-profile class may run on. Each profile class (`package`,
`hub-import`, `llm`) has requirements a driver's declared capabilities must meet. A driver that
fails one is refused `DRIVER_CAPABILITY_REFUSED`, unless an unexpired security exception waives
that one requirement for that one driver and profile class.

The baseline was reviewed once, in task 1.0a. This page is how it changes afterwards.

## What changes need which review

| Change | Where | Review |
|---|---|---|
| A new driver family that meets the existing requirements | `registry.yaml` only | The driver's own acceptance (`CONTRIBUTING.md`); the security reviewer confirms the declared capabilities in its record |
| A new capability **value** (a network mode, an image or bundle delivery) | the value sets in `capability_policy.py` (`ISOLATED_NETWORK_MODES`, `DIGEST_IMAGE_DELIVERY`, `VERIFIABLE_BUNDLE_DELIVERY`) and the registry schema | Security review of what the value guarantees, recorded in the pull request |
| A new **requirement**, or a stricter one | `POLICY` and its `Requirement` | Security review; every registered driver is checked against it in the same pull request |
| A new **profile class** | `ProfileClass`, `PROFILE_CLASSES` and `POLICY` | Security review of the class's requirements, plus a review by the profile's owners |
| A weaker requirement | `POLICY` | Not done in place. Use an exception record with an expiry, or a new profile class reviewed as above |
| An exception for one driver and profile class | `extensions/model-runtime-drivers/exceptions/<driver>-<profile>.md` | Security review; a named reviewer and an expiry |

A requirement is code, not configuration. Its `holds` function reads only the registry entry
(and the requested accelerator), so nothing a package or request carries can satisfy it.

## Adding a capability value or a requirement

1. Write down what the value or requirement guarantees and how the platform enforces it. For
   example, `vpc-isolated-s3-only` means the runtime has no route out except an S3 gateway
   endpoint, and the foundation template creates no NAT or internet gateway.
2. Change `capability_policy.py` and its tests in `backend/tests/models/runtime/test_capability_policy.py`.
   A new requirement needs a test that a driver lacking it is refused, and one that every
   registered driver still gets the decision you expect.
3. If a currently installable driver would be refused, the same pull request either raises
   that driver's declaration (with its platform evidence) or adds a time-limited exception for
   it. It never ships a refusal for a running driver by surprise.
4. Update `acceptance.md` of every affected driver (the "Security review" section).

## Adding a profile class

A profile class is the serving class a Deployment is validated for (`package`, `hub-import`,
`llm`). A new one needs:

- its requirements in `POLICY`, starting from `_BASELINE` (a class weaker than the baseline is
  not a profile class, it is an exception);
- the class in the `ProfileClass` literal and in `PROFILE_CLASSES`, which every policy test
  iterates;
- a test per registered driver with the decision.

## Security exceptions

An exception waives named requirements for one driver and one profile class, for a limited
time. The file is `extensions/model-runtime-drivers/exceptions/<driver>-<profile>.md`, with YAML front
matter:

```markdown
---
id: MRX-0001
driver: <driver-id>
profile_class: package
waives: [network-isolated]
reviewer: <security reviewer alias>
approved_on: 2026-12-01
expires_on: 2027-06-01
reason: <what is waived, why it is acceptable, and what replaces the control meanwhile>
---
# <driver> for <profile>: <one-line summary>

The evidence the reviewer saw, and the plan that removes the exception before it expires.
```

A deployment or profile must still **reference** the exception's ID for it to apply; an
unreferenced record grants nothing.

### What CI checks

`audit_exceptions` in `capability_policy.py` runs on every push through
`test_every_real_exception_record_is_valid_and_not_about_to_expire`. It fails when a record:

- does not parse, or its file name does not match its driver and profile class;
- names a driver that is not in `registry.yaml`;
- waives a requirement its profile class does not have;
- runs longer than 365 days from approval;
- has expired, or expires within 30 days.

The 30-day window is deliberate: the build goes red while the driver still installs, so the
owner renews (a new review and a new expiry) or removes the exception before anything is
refused at runtime. At runtime, `check` refuses an expired exception on its expiry date
whatever CI says.

`test_no_real_exception_record_grants_anything` also fails while any record exists. The merge
request that adds the first one updates that test with the decision it records.
