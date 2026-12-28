# Lock Attribution Connector

Development custom integration for Home Assistant. Keeps controller-source
attribution and optional credential-to-account associations outside TTLock BLE.
The connector provides native credential name fields and account selectors on
one **Lock Attribution Connector** device.

## Status and prerequisites

This is development code, not a standalone replacement for TTLock BLE or Matter Hub.

- Home Assistant 2026.12.2 or newer.
- TTLock BLE with [#202](https://github.com/roquerodrigo/ha-ttlock-ble/pull/202)
  and [#203](https://github.com/roquerodrigo/ha-ttlock-ble/pull/203).
  Stock TTLock BLE 3.13.3 does not export the required exact command context.
- Controller-source reports require Matter Hub
  [#583](https://github.com/RiDDiX/home-assistant-matter-hub/pull/583).
- Recovery after a lost Bluetooth command reply additionally requires SDK
  [#147](https://github.com/roquerodrigo/ttlock-ble/pull/147).
  That change is not in published SDK 0.4.1.

These are development prerequisites, not changes bundled into this repository.
This publication does not claim a controlled physical-lock end-to-end test of
this exact package or verification of the lost-reply scenario on hardware.

## Install

Copy `custom_components/lock_attribution` into your Home Assistant
`config/custom_components` directory, restart Home Assistant, then add
**Lock Attribution Connector** through **Settings → Devices & Services → Add
Integration**. It discovers supported loaded locks and their operation entities.
There is no YAML configuration or separate attribution connection to configure.

Alternatively add this repository as a custom Integration repository in
HACS / Home Assistant Marketplace. It is not listed in the default catalog.
The provider prerequisites above still apply.

## Credential names and accounts

The connector uses native text and select entities on one Configuration list:
**Card slot 1 name**, **Card slot 1 account**, **Passcode slot 1 name**, and so on.
Slot numbers are display ordering within each credential kind, not Matter Hub
slot identities.

Editing a name calls `text.set_value` on that exact TTLock BLE credential-name
entity. It does not change the credential itself or operate the lock.
Account selectors show the selected Home Assistant account or **Unassigned**.
A unique matching account name supplies the default association; explicit
overrides and unassignment are supported. Actual original Home Assistant caller
attribution takes precedence over a physical credential's account association.

Name-based account associations are display/attribution metadata, not proof that
the person authenticated to Home Assistant. Do not use this metadata or the
sensor context as an access-control decision.

## Last unlocked by

The sensor displays a person and source, for example `Alice (via Home Assistant)`
or `Alice (via Keypad)`. A validated controller-source report without a known
person can display the source alone. Matching uses the exact operation identity
and original Home Assistant command context, never a nearby timestamp.
The receiving WebSocket endpoint checks the authenticated caller's control
permission and original command identity. Metadata delivery does not repeat
the physical lock command.

The current package keeps the restored sensor implementation, without the
experimental timestamp-in-state/history changes. Repeated operations with the
same display value are not guaranteed separate native history entries.
The **Last unlocked by** display name does not rename existing entity IDs.
Existing provider entities and their events remain unchanged.

## Matter Hub credential names

Automatic BLE-to-Matter credential-slot discovery and name backpopulation are
unfinished. Never infer those links from matching names or assume the displayed
BLE slot number is a Matter Hub slot number.
The code contains a name-only Matter Hub client and exact-link plumbing, but this
is not an advertised working automatic synchronization feature. The current
client defaults to `http://127.0.0.1:8482`; deployments with a different port or
access restriction cannot use that path unchanged.
No PIN, passcode, PIN hash, pairing code, or lock key is needed for attribution
or credential-name editing.

## Development

Python 3.14.2 or newer is required. Install development dependencies with
`uv sync --group dev`, then run:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy custom_components/lock_attribution
uv run pytest
```

Optional cross-project tests use `TTLOCK_TEST_SOURCE` and
`MATTERHUB_TEST_SOURCE` pointing to matching provider and sender checkouts.
Those tests mock Bluetooth; they are not physical-lock validation.
Private deployment scripts, credentials, local installation records, and
rejected section-heading/child-device UI experiments are not published here.
