# openhop-channelarchive-plugin

<p align="center"><img src="docs/logo.png" alt="Channel Archive logo" width="360"></p>

**Channel Archive** is a plugin for the [openHop](https://openhop.dev) Repeater that keeps a searchable archive of the **hashtag** channels and the **Public** channel you choose, so you can find what was said on them. It is receive-only: it never transmits and runs no companion. It reads the channel packets openHop has already logged, through openHop's own HTTP API on the same machine, and decrypts only the channels you opted in.

It needs openHop Repeater 1.1.4 or newer and an openHop API token. Read [Connect](docs/USING.md#connect) before you install it: that token is more powerful than Channel Archive needs.

## Install

Either:

- install **Channel Archive** from the [openCatalog plugin](https://github.com/texasmesh/openhop-opencatalog-plugin), which reads the [texasmesh/opencatalog](https://github.com/texasmesh/opencatalog) catalogue; or
- download `openhop_channelarchive_plugin-<version>-py3-none-any.whl` from the [Releases page](https://github.com/texasmesh/openhop-channelarchive-plugin/releases) and upload it with **Install** on the repeater's **Plugins** page.

Then enable **Channel Archive**, open its page and go to **Connection**. Nothing is archived until you connect and opt a channel in.

## Guide

Setting it up, every setting, and what it stores and sends: [docs/USING.md](docs/USING.md), also at [openbot.party/plugins/channelarchive/guide](https://openbot.party/plugins/channelarchive/guide).

## Development

Python 3.10 or newer.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
ruff check .
pytest
```

The design and threat-model notes are in [docs/DESIGN.md](docs/DESIGN.md) (Revision 1 overrides the draft above it). openHop plugin facts are in [docs/GUIDE.md](docs/GUIDE.md), and [docs/CATALOGUE.md](docs/CATALOGUE.md) covers listing a release in a catalogue.

Channel Archive is built from [openhop-plugin-starter](https://github.com/texasmesh/openhop-plugin-starter) and vendors `meshkit` 0.1.0 (`channelarchive/_vendor/meshkit`), shared with Mesh Lens and Mesh Bridge.

## Support

If Channel Archive is useful to you, you can [buy me a coffee](https://buymeacoffee.com/zfouts).

## License

MIT. See [LICENSE](LICENSE).
Licenses and attribution, outside services and what leaves the repeater: [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md).
