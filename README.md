<div align="center">

![Lock Attribution Connector](custom_components/lock_attribution/brand/logo.png)

**See who locked or unlocked the door, and edit credential names in one place.**

[![Marketplace Custom](https://img.shields.io/badge/MARKETPLACE-CUSTOM-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://github.com/Wheemer/lock-attribution-connector)
[![Home Assistant 2026.12.2+](https://img.shields.io/badge/HOME%20ASSISTANT-2026.12.2%2B-41BDF5?style=for-the-badge&logo=home-assistant&logoColor=white&labelColor=555555)](https://www.home-assistant.io/)
[![Version 0.2.4](https://img.shields.io/badge/VERSION-0.2.4-22C55E?style=for-the-badge&logo=github&logoColor=white&labelColor=555555)](https://github.com/Wheemer/lock-attribution-connector)

</div>

Lock Attribution Connector is a Home Assistant integration for TTLock BLE locks. It shows who last unlocked the door, keeps credential names and Home Assistant account matches on one device page, and can receive the Matter controller source from Matter Hub.

📦 [Installation](#installation) · 🔑 [Credential names](#credential-names-and-accounts) · 👤 [Last unlocked by](#last-unlocked-by) · 🏠 [Matter Hub](#matter-hub) · 🛠️ [Troubleshooting](#troubleshooting)

> [!TIP]
> **Edit names on the connector.** Change **Card slot 1 name** or **Passcode slot 1 name** there. The connector writes that name back to the matching TTLock BLE credential. It does not change the card, passcode, or fingerprint itself.

## Installation

**Requires Home Assistant 2026.12.2 or newer.**

This integration also needs:

- TTLock BLE with [#202](https://github.com/roquerodrigo/ha-ttlock-ble/pull/202) and [#203](https://github.com/roquerodrigo/ha-ttlock-ble/pull/203). Stock TTLock BLE 3.13.3 does not export the command context used for exact matching.
- Matter Hub [#583](https://github.com/RiDDiX/home-assistant-matter-hub/pull/583) for controller-source reports from Google Home and other Matter controllers.
- SDK [#147](https://github.com/roquerodrigo/ttlock-ble/pull/147) for recovery after a lost Bluetooth command reply. That change is not in published SDK 0.4.1.

### Home Assistant Marketplace (recommended)

[![Open Marketplace repository](https://my.home-assistant.io/badges/hacs_repository.svg "Open Marketplace repository")](https://my.home-assistant.io/redirect/hacs_repository/?owner=Wheemer&repository=lock-attribution-connector&category=integration)

1. On Home Assistant **2026.11 or newer**, open **Settings > Marketplace**.
2. Open the menu and choose **Custom repositories**.
3. Add `https://github.com/Wheemer/lock-attribution-connector` as an **Integration**.
4. Open **Lock Attribution Connector** and choose **Download**.
5. Restart Home Assistant.
6. Go to **Settings > Devices & services > Add integration**, search for **Lock Attribution Connector**, and add it.

On older Home Assistant versions with **HACS** installed, add the same custom repository there instead.

### Manual install

1. Copy `custom_components/lock_attribution` into Home Assistant's `config/custom_components/` folder.
2. Restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration**, search for **Lock Attribution Connector**, and add it.

The integration finds supported loaded locks and their operation entities. There is no YAML configuration.

## Credential names and accounts

The connector uses native text and select entities on one **Lock Attribution Connector** device:

- **Card slot 1 name** and **Card slot 1 account**
- **Passcode slot 1 name** and **Passcode slot 1 account**
- and so on for each discovered credential

Slot numbers are display order within each credential kind. They are not Matter Hub slot numbers.

Editing a name calls `text.set_value` on that exact TTLock BLE credential-name entity. Account selectors show the linked Home Assistant account, or **Unassigned**. A unique matching account name can supply the default association. You can override that match or leave it unassigned.

If Home Assistant already knows who made the lock or unlock call, that original caller is used. A name-to-account match is display metadata. It is not proof that the person signed in to Home Assistant, and it is not an access-control decision.

## Last unlocked by

The **Last unlocked by** sensor shows a person and source, for example `Alex (via Home Assistant)` or `Alex (via Keypad)`. If a Matter controller source is known and the person is not, the sensor can show the source alone.

Matching uses the exact operation identity and the original Home Assistant command context. It does not use a nearby timestamp. The connector checks that the reporting caller can control the lock. Sending attribution metadata does not repeat the physical lock command.

## Matter Hub

Matter Hub can report the controller source for a lock, unlock, or open command. The connector uses that report together with the lock's own operation record.

Automatic discovery of Matter Hub credential slots, and writing names back to those slots, is unfinished. Do not treat a matching display name as proof that a Matter Hub slot is linked to a TTLock BLE credential.

## Troubleshooting

### The integration is missing after download

Restart Home Assistant, then add **Lock Attribution Connector** from **Settings > Devices & services**.

### Last unlocked by does not show a Matter controller

Confirm Matter Hub includes the lock-attribution sender, and that TTLock BLE is exporting the original command context. A Home Assistant app unlock or a keypad unlock will show those sources instead.

### A credential name did not change on the lock

Edit the name on the connector device, not only on the TTLock BLE credential page. The connector writes the name to that exact TTLock BLE text entity. If TTLock BLE is unavailable, the write cannot complete.

### Marketplace cannot find the repository

Add `Wheemer/lock-attribution-connector` as a custom **Integration** repository. It is not in the default Marketplace catalog.
