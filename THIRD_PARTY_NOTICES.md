# Third-party notices and source attribution

This is an initial source-level inventory, not a complete release SBOM or legal review. Release packaging will inventory exact shipped versions, license texts and corresponding-source obligations.

| Component | Current relationship | License / notice |
| --- | --- | --- |
| [MiroFish](https://github.com/666ghj/MiroFish/tree/60757b3c825d577a1d7a86ab1ba6d5c21f51c261) | All 128 original files matched the archived Git tree. The current package replaces the inherited icon, logos, screenshots, QR artwork and covers with NexaWeave graphics. | Imported [GNU AGPL v3 license](LICENSE) and existing file notices retained. ZIP hash and mapping in [archive manifest](docs/upstream/archive-manifest.json). See [local changes](docs/upstream/patches.json). |
| [OASIS / CAMEL](https://github.com/camel-ai/oasis) | See the adapter credits below. The [import patch](tools/apply_native_import_patch.py) uses excerpts from `camel-oasis==0.2.5` in `oasis/social_platform/recsys.py` to defer optional recommender imports. | Copyright 2023 CAMEL-AI.org. [Apache License 2.0](docs/licenses/camel-oasis-0.2.5-LICENSE.txt). |
| [Graphiti](https://github.com/getzep/graphiti) | Locked knowledge-service dependency `graphiti-core==0.30.2`. Wheel `graphiti_core-0.30.2-py3-none-any.whl` with SHA-256 `97674a49514130db175faecf23221ce9338240be3cbe13a7e23e5a5033892b9f`. | Wheel metadata declares Apache-2.0. [License text shipped in the wheel](docs/licenses/graphiti-core-0.30.2-LICENSE.txt). |
| [Neo4j Community](https://neo4j.com/open-source-project/) | Approved self-hosted database target; no binary bundled in U00 | GPLv3 Community terms; packaging and version to be reviewed. |
| [PyMuPDF / MuPDF](https://pymupdf.readthedocs.io/en/latest/about.html) | Declared in inherited backend dependencies | AGPL/commercial terms apply according to distribution/use. |
| Zep Cloud | Legacy integration remains in imported source and lockfile; not a target runtime prerequisite | Provider client and service terms require review if redistributed/used. |
| Other Python and npm dependencies | Declared in inherited locks | Each pinned-version license and notices must be inventoried for release. |

The root `LICENSE` is the unchanged inherited AGPL-3.0 text. The upstream star-history component retains its own [notice](.github/star-history/THIRD_PARTY_NOTICES.md). Replacing Zep with Graphiti does not change the inherited MiroFish license. No upstream endorsement is claimed.

## Native Reddit profile adapter

`backend/app/services/native_reddit_profiles.py` adapts the component construction
in `camel-oasis==0.2.5`'s `oasis/social_agent/agents_generator.py`
(`generate_reddit_agent_graph`) and the prompt in
`oasis/social_platform/config/user.py` (`UserInfo`). Copyright 2023 CAMEL-AI.org,
licensed under Apache-2.0. The [dependency license text](docs/licenses/camel-oasis-0.2.5-LICENSE.txt)
is retained from that installed distribution. The local changes validate partial
profiles and render missing optional demographics as not supplied, while using
the native agent, tool, graph and environment implementations. Existing upstream
notices and the root MiroFish license remain in place.
