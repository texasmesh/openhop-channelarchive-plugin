# Licenses and attribution

Channel Archive is free software under the [MIT License](../LICENSE).
Copyright (c) 2026 openhop-channelarchive-plugin contributors.

The plugin page shows the same information on its **About** tab, from
[`about/about.toml`](../about/about.toml).

## Data and services

Channel Archive talks to no outside services. It reads the channel packets
openHop has already logged, through openHop's own API on this repeater.

## What leaves the repeater

Nothing leaves this machine except a file you export yourself. No telemetry.

| To | What is sent | When |
|---|---|---|
| openHop on this repeater (`127.0.0.1:8000` by default; loopback only) | `GET /api/filtered_packets` (group-text packets) and `/api/stats` (to check the token and read the site name for the consent notice), with the API token in `X-API-Key` and User-Agent `meshkit/<version>`. Stays on this machine. | Packets every `poll_seconds` (default 15) while a channel is active, and page by page during a backfill you turn on; stats when no channel is active, when you opt a channel in (for the notice), and once to test a new token |
| openHop's plugin manager on this repeater (local socket `plugin-manager.sock`) | A status request for Channel Archive itself. Stays on this machine. | Every 30 seconds |
| Your browser, as a file | The search results you export (up to 10,000 messages). Once downloaded, the file is outside the archive's retention and deletion. | Only when you export |
| The mesh | Nothing. Channel Archive never transmits; you post the consent notice on the channel yourself. | Never |

Nothing else; no telemetry. The page loads nothing from other sites.

## Software

Channel Archive runs on these libraries (installed by openHop's plugin
manager):

| Package | License | Notes |
|---|---|---|
| [openhop-core](https://github.com/openhop-dev/openhop-core) | MIT | MeshCore channel crypto, used by meshkit |
| [PyNaCl](https://github.com/pyca/pynacl) | Apache-2.0 | Used by openhop-core |
| [cffi](https://github.com/python-cffi/cffi) | MIT-0 | Used by PyNaCl |
| [pycparser](https://github.com/eliben/pycparser) | BSD-3-Clause | Used by cffi |
| [PyCryptodome](https://www.pycryptodome.org/) | BSD-2-Clause AND Unlicense AND MIT | Used by openhop-core |
| [PyYAML](https://pyyaml.org/) | MIT | Used by openhop-core |

It also ships meshkit (MIT), vendored in `channelarchive/_vendor/meshkit/`
(version and source commit in `VENDORED.json`): channel decryption, text
sanitising and the openHop API client.

The full list, with versions and licenses, is in the SBOM (`sbom.cdx.json`,
CycloneDX) attached to each [release](https://github.com/zfouts/openhop-channelarchive-plugin/releases)
and summarised on the About tab.

Channel Archive decrypts [MeshCore](https://github.com/meshcore-dev/MeshCore)
hashtag channels (MeshCore is MIT licensed) and runs as a plugin of openHop
Repeater ([openhop-dev](https://github.com/openhop-dev)).

## Fonts

The page and panel titles use [Michroma](https://github.com/googlefonts/Michroma-font)
(`ui/fonts/Michroma-Regular.ttf`), Copyright 2011 The Michroma Project
Authors, under the [SIL Open Font License 1.1](../ui/fonts/OFL.txt). The page
loads no web fonts or scripts from other sites.

## Icon

The Channel Archive icon (`ui/icon.png`) was generated programmatically for
this project (a stdlib PNG script), with no third-party assets. It is part of
this project, under its license.

## Acknowledgements

- The [MeshCore](https://github.com/meshcore-dev/MeshCore) protocol (MIT),
  whose hashtag channels Channel Archive decrypts (through openhop-core).
- [openHop Repeater](https://github.com/openhop-dev), whose API Channel
  Archive reads. Channel Archive is one of its plugins.
- [OpenBot](https://github.com/zfouts/openhop-openbot-plugin), whose channel
  decryption meshkit ported, so Channel Archive runs on it.
- [openhop-plugin-starter](https://github.com/zfouts/openhop-plugin-starter),
  the template Channel Archive was made from.

## Disclaimer

Channel Archive is open-source software under the MIT license, provided as is,
with no warranty, and we aren't responsible for what happens when you run it.
We test it and run it ourselves, but we're human: mistakes happen, and any
software can have bugs or security holes nobody has found yet.

openHop plugins aren't sandboxed. They run with your repeater's full
permissions, so do your own checks before you install anything. If you install
plugins from a catalogue, whoever controls it decides what your repeater
installs, so only use one run by someone you trust.

We're not affiliated with or endorsed by the openHop project.
