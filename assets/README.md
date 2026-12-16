# Assets

> **On the dashboard computer, don't put anything in this folder.**
> Your asset slots go in the workspace's `assets/` folder, by default
> `workspace/assets/` inside this bopOS folder. In the dashboard,
> **Settings → Workspace** shows where it is, and **Open in Finder** opens it.
> The dashboard doesn't read this folder: a slot left here isn't sent anywhere,
> and start-up prints the lines that move it into the workspace.
>
> On a device, this folder is where the slots the dashboard sends are
> installed. The device manages it; you don't need to touch it there either.

An **asset slot** is one independently managed folder of project media or data
deployed by bopOS. On the dashboard computer it lives in the workspace:

```text
workspace/assets/
  belief-system-000/
    voices/
    textures/
  belief-system-001/
    voices/
```

Everything below a slot is opaque to bopOS. Slots may contain audio, text,
images, models, or any other files a patch or engine needs. Choose boundaries
operationally: content that should be sent, updated, rolled back, and removed
together belongs in one slot.

At launch, engines receive the ordered list of absolute folders for every
installed asset slot through the run context. Adding or removing a slot
changes that list on the next engine start; updating content inside an
already-listed slot is visible in place. There is no reserved `samplepacks`
folder or patch-local compatibility path; sample libraries are ordinary named
slots like any other asset content.

## Using a slot

![The Assets tab comparing the host catalog with one device's observed inventory](../docs/images/tab-assets.png)

1. Copy or create the slot folder in the workspace's `assets/` on the dashboard host.
2. Open **Assets** in the dashboard and refresh the host catalog.
3. Choose **All** (every online physical device that is assigned to a Seat) or
   one such device.
4. Use **Send** for an absent slot or **Update** when its content is stale. With
   **All** the button reads **Send to N**, counting the devices that don't
   already hold the current slot; those that do are skipped.
5. Use a new side-by-side slot name for substantial revisions when rollback
   matters—for example, send `belief-system-001`, switch the patch to it, then
   remove `belief-system-000` after a confidence period.

Sends to several devices wait in a queue shown above the catalog. The dashboard
sends to up to four devices at once (**Devices at once**, default one; one is
the gentlest on a shared Wi-Fi network, and a wired connection for the
dashboard machine helps most), shows how many megabytes each has received, and
an exact percentage when the slot was absent on that device. **Cancel
remaining** drops the devices still waiting; a device already fetching
finishes, because a transfer can't be cancelled on the device. A device that
fails shows why and offers **Retry**. The queue lives in the dashboard: a
restart empties it, and each device's own inventory remains the record.

Updating an existing slot changes files in place while the engine keeps
running. If the active patch declares that slot, it may observe a partial
update. The dashboard warns before continuing; it does not stop or restart the
engine automatically.

Slot names must be a single visible folder name: do not start with `.`, and do
not use `/`, `\`, control characters, or a NUL character. Dot-prefixed
entries, symlinks, and in-progress `.part` files are excluded from catalogs
and fingerprints.

## Repository boundary

Asset content is intentionally kept out of Git because it may be large or
installation-specific: the workspace is ignored, and this README is the only
tracked file in `assets/`.
Distribute slot content through the dashboard workflow or the installation's
separate media storage—not by committing it to the bopOS repository.
