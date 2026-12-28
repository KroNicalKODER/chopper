# The extension in the Chrome Web Store

Text for the listing, and the steps. Saved as a draft on 2026-12-28, not published yet.

- **Item ID:** `flicfffihedjjhoegbjopejncdacfodd`
- **Public key** (the ID is calculated from it, checked): `MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAkQ8YS9IHDGcNo1Xijk1IwPguonZK4fOT3yGq96+nnXut4tUJ6Dm5OP0npH9fgMB0tPRkzdxHSGhniB8A3dSrkKxuNfIchD5hBl4RGQ5F20we3wIkdSIr1YNXgJyuSUMsZTMyqy4Y+w7UZjAiCnJXF+khOE28Qb+jRb7xJiJxBnXjml4DsBQkRTTuNJkInZ44F0lkMJBRyRi7jglXD5n96PRzU3jOji6A/mOzsxpHC+tRKXdvpxnFHI4ILrtT0joRDz2ILhD0IQzFgJWyJmmaSdEH/3SoVD4ZCvyoCJ3e5KBBsZAtRmDL8E4qVRjpxEXvoLmxEo23bnPU3VlkZx0tBQIDAQAB`
- **Still empty in the draft:** the privacy policy's address, the three "I do not ..." statements (the publisher's own to make), Distribution, Test instructions.

## Listing

- **Name:** Chopper
- **Summary:** the `description` in `chopper/src/chopper/extension/manifest.json`
- **Category:** Workflow & Planning
- **Description:**

> Chopper lets the AI agent you choose do jobs for you in your own Chrome, while you keep working in your other tabs.
>
> You need the free Chopper app for Windows. The extension does nothing without it.
>
> - Works only in tabs it opened itself, in an orange group named "Chopper".
> - Buttons that send, buy, post or delete wait for your Approve in the app.
> - Record a job once by doing it yourself. Chopper can repeat it without any AI.
> - Stop it at any time from the extension's menu or from Chrome's own bar.
>
> Chopper is open source. It has no account, no analytics and no server.

- **Single purpose:** lets the Chopper app on the same computer carry out the user's tasks in tabs the extension opened for it.

## Why each permission

| Permission | Reason to give |
|---|---|
| `debugger` | Clicks, typing and reading in Chopper's own tabs go through it. Pages accept only trusted clicks and keys for many controls, and other extension interfaces cannot send those. Chrome shows its bar the whole time. |
| `nativeMessaging` | The only connection of the extension: to the Chopper app on the same computer. |
| `tabGroups` | Keeps Chopper's tabs in one group named "Chopper", so the user sees which ones they are. |
| `scripting` | Shows the "Chopper is working here" sign and marks the clicked spot in Chopper's own tabs. |
| `storage` | Remembers which tabs are Chopper's while Chrome runs. |
| `alarms` | Looks for the Chopper app again when it was closed. |
| All sites | The user decides which sites a task needs, so they are not known beforehand. Chopper reads and acts only in its own tabs; of the user's tab it notes only which one it was, to return to it. |

- **Remote code:** no.
- **Data use to tick:** website content, web history (addresses of Chopper's tabs), user activity (clicks and typing while teaching), personally identifiable information and authentication information (a page or a typed field can hold them). None is sold or
  used for anything but the task.
- **Privacy policy:** https://github.com/KroNicalKODER/chopper/blob/main/PRIVACY.md

## Steps

1. Make a developer account (Google charges a one-time fee) and turn on two-step sign-in.
2. Run `installer/store_package.py` (from `chopper/`). It makes the zip and the pictures in `chopper/build/store/`. The zip has no `key`: the store refuses a manifest that holds one.
   Upload the zip and save it as a draft.
3. On the item's Package tab, click **View public key**. Put that key in `manifest.json` (`key`) and the item's ID in `EXTENSION_ID` (`surfaces/browser/bridge.py`),
   then run `probes/verify_extension.py`. Until then an installed Chopper can be told the ID with `CHOPPER_BROWSER_EXTENSION_IDS`.
4. Add the two pictures (1280x800), the small tile (440x280), the text above and the privacy policy. For the reviewer: a link to the installer and a short video.
5. Put the store page's address in `site/links.js` (setup page). Change the app's setup steps from "Load unpacked" to the store page and build the installer.
6. Submit for review only when the installer and the privacy policy have public addresses: the extension does nothing without the app, so a reviewer could not try it.
