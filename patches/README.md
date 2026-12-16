# Patches

> **On the dashboard computer, don't put your patches in this folder.**
> Your patches go in the workspace's `patches/` folder, by default
> `workspace/patches/` inside this bopOS folder. In the dashboard,
> **Settings → Workspace** shows where it is, and **Open in Finder** opens it;
> **New patch** creates patches there for you. The dashboard doesn't read this
> folder for your patches: one left here isn't listed or sent, and start-up
> prints the lines that move it into the workspace.
>
> This folder holds only what ships with bopOS: the demos `demo-pd/` and
> `demo-sc/` (the dashboard copies them into the workspace when it starts), and
> the template New patch uses. On a device, it is where the patches the
> dashboard sends are installed.

Each immediate child directory of a `patches/` folder is one patch, laid out
the same on the dashboard computer and on devices. The step-by-step authoring
and deployment guide is [docs/COMPOSING.md](../docs/COMPOSING.md); this file
is the layout and manifest reference.

On the dashboard host your patches live in the workspace (see
[dashboard/README.md](../dashboard/README.md#workspace)), by default
`workspace/` inside the bopOS folder. The first start copies the demos there;
these tracked copies stay the source. The host layout is:

```text
bopOS/
  patches/
    .templates/
      bopos-template.pd
    demo-pd/
    demo-sc/
    active_patch.txt
  pd/
  workspace/
    patches/
      demo-pd/
      demo-sc/
      <composer-name>/
    assets/
      <slot>/
    projects/
    host/
    pd -> ../pd
```

The `pd` link lets a patch's `-path ../../pd` declares find the framework from
the workspace, so a patch reads the same on the host and on a device, where
patches still sit in `patches/` beside `pd/`.

`.templates/bopos-template.pd` is Bob's immutable Pure Data stub for the
dashboard's **New patch** action. The hidden directory is outside patch catalog
listing. New patch copies that file byte-for-byte to `<name>/main.pd`; dashboard
code never authors or modifies Pure Data source. If the template is unavailable,
New patch still writes the manifest and reports that `main.pd` must be supplied
before the patch can launch.

Composer-owned patch directories may be ordinary folders or independent Git
repositories. They are ignored by the bopOS repository, as is the whole
workspace; only the demos are tracked. Device copies receive their content through dashboard push.

## Required manifest

Every patch requires a valid `bopos.patch.json`. The manifest declares at
least the engine and entry point, so the entry point is not required to be
`main.pd` and the engine is not required to be Pure Data.

```json
{
  "engine": "pd",
  "entrypoint": "main.pd",
  "controls": [],
  "caps": [],
  "slots": []
}
```

`controls` is one ordered list of parameters and events the dashboard can
render. Each parameter uses an explicit `kind`: `float`, `int`, `toggle`,
`enum`, or `text`. Events use `kind: "event"` and document actions the patch
handles. Each event has a `name`, optional
structural `path`, and a `fields` list of up to 16 typed fields. A field is a
parameter declaration without `path` or `dashboard` (same `name`, `kind`,
range, `options` and `default`), plus an `optional` flag; optional fields trail
the required ones and carry a default. Events are delivered as
`/e/<identity>` with each field in its kind's OSC tag. The Patch editor edits
the field list like the parameter list, and the fire controls offer one control
per field.
Declarations do not filter event traffic, so well-formed undeclared identities
are still delivered.

Legacy manifests with separate `params` and `events` arrays still load as
events followed by parameters. Use either that form or `controls`, never both.
Changed editor saves write `controls`; saves with no semantic change preserve
the original bytes. The `controls` form requires v1.1.0 nodes: keep legacy
manifests until every device is updated, as described in
[the mixed-fleet guidance](../docs/releasing.md#mixed-fleets).

Missing or invalid manifests fail launch loudly. Patch-level `bopos.config`
and its `SAMPLEPACKSURL` workflow are retired.

## Distribution workflows

The normal composer workflow is host-mirrored:

1. Create or copy a directory under `patches/`.
2. Add and validate its `bopos.patch.json`.
3. In the dashboard's Patches tab, select it as the fleet patch and press
   **Deploy as fleet patch** (one confirmed operation for all online
   assigned devices; per-device patch mixtures are not a supported mode).

Deployment uses `/os/fetch` with the `patch:<name>` slot. It converges each
node's `patches/<name>/` directory to the host copy, including pruning files
that no longer exist on the host, then restarts the audio engines into the
new patch.

Patches reach devices only through dashboard push; a successful staged,
validated push replaces an existing clone and removes its local Git metadata,
with rollback on failure. Host authoring repositories remain supported; their
Git metadata is not distributed.

Assets live in sibling directories under `assets/` and are sent separately.
At launch, the framework supplies the ordered list of absolute installed
asset-slot folders to the engine through its run context. Adding or removing a
slot changes that list on the next engine start.

## Active patch

`active_patch.txt` stores the name of the active patch.
