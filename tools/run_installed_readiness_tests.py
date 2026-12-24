"""Main-owned, installed-only W8.1 check against a fresh disposable PostgreSQL fixture."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
TEST = ROOT / "services/knowledge/tests/test_installed_readiness_http_integration.py"
CASE = "test_clean_installed_migrations_and_owned_metadata_restart"
RETAINED_OCR_CASE = "test_installed_research_local_ocr_upload_and_restart"
RETAINED_OCR_SELECTION = "NEXAWEAVE_TEST_SCANNED_OCR"
OCR_SOURCE_VALIDATION_PIN = (4329, "44118e9367d9caf97d99a16fe4d96f2972b4e3b8ad7f244344da16210ac8df90")
MANAGED_SELECTION = "NEXAWEAVE_W81_MANAGED_READINESS"
MANAGED_ADDRESS = "NEXAWEAVE_W81_MANAGED_TEMPORAL_ADDRESS"
MANAGED_FIXTURE = "127.0.0.1:17233"
MANAGED_WITNESS = "installed_managed_readiness_passed"
MANAGED_RETAINED_NATIVE_CASE = "test_installed_managed_retained_native_shutdown"
MANAGED_RETAINED_NATIVE_SELECTION = "NEXAWEAVE_W55_MANAGED_RETAINED_NATIVE_SHUTDOWN"
MANAGED_RETAINED_NATIVE_WITNESS = "installed_managed_retained_native_shutdown_passed"
MANAGED_PROTECTED_NATIVE_CASE = "test_installed_managed_protected_native_start"
MANAGED_PROTECTED_NATIVE_SELECTION = "NEXAWEAVE_W55_MANAGED_PROTECTED_NATIVE_START"
MANAGED_PROTECTED_NATIVE_WITNESS = "installed_managed_protected_native_start_passed"
MANAGED_REPORT_CASE = "test_installed_managed_selected_event_report"
MANAGED_REPORT_WITNESS = "installed_managed_selected_event_report_passed"
MANAGED_REPORT_SELECTION = "NEXAWEAVE_W21_MANAGED_SELECTED_EVENT_REPORT"
MANAGED_REPORT_CONTRACT_PIN = (29629, "26bde469446b503b5dca5888dff5e309d86d00dbab15cd03f5b59915df5510c3")

MIGRATIONS = {
    "nexaweave_storage": (
        "0001_project_revisions.sql",
        "0002_source_evidence.sql",
        "0003_research_imports.sql",
        "0004_source_binaries.sql",
        "0005_legacy_reports.sql", "0006_source_documents.sql", "0007_investigations.sql", "0008_report_reviews.sql",
    ),
    "nexaweave_knowledge": ("0001_knowledge_operations.sql", "0002_scope_bindings.sql"),
    "nexaweave_execution": (
        "0001_budget_admission.sql", "0002_spending.sql", "preparations_0001.sql", "preparations_0002.sql", "preparations_0003.sql", "preparations_0004.sql", "preparations_0005.sql", "preparations_0006.sql",
        "native_runs_0001.sql", "native_runs_0002.sql", "native_runs_0003.sql", "native_runs_0004.sql",
        "native_launch_0001.sql", "native_launch_0002.sql", "native_launch_0003.sql",
        "native_launch_0004.sql", "native_launch_0005.sql", "native_launch_0006.sql", "actor_0001.sql", "activity_0001.sql", "activity_0002.sql",
        "report_0001.sql", "followup_0001.sql",
    ),
}
MIGRATION_PINS = {
    ("nexaweave_execution", "migrations/preparations_0006.sql"): (3167, "aa8d1c7f125dade519761b2d26cdf17ec47e96d1905d9097fb88f45f0c455c63"),
    ("nexaweave_execution", "migrations/preparations_0005.sql"): (3485, "5aa06479e7251ae8a62b27471ca6a88bebe8fab9ec03cefb052747c27e64e0ae"),
    ("nexaweave_execution", "migrations/preparations_0004.sql"): (4166, "7bf192619c21746f623334d718384c5c647597bbf5ec8020887e653ac1e70de3"),
    ("nexaweave_execution", "migrations/preparations_0003.sql"): (2369, "f05238ba4e8eba7bf1436312ef7ce42176e2550ca4edefafa1f3035c82a8abfd"),
    ("nexaweave_execution", "migrations/activity_0002.sql"): (1440, "341e9953e17e7a8aa5db64681f7a3195b6ae873cc094f48189bdcedfdaf40fce"),
    ("nexaweave_execution", "migrations/native_launch_0006.sql"): (7233, "7f012e3b75e7c18b5e5559cd5baf7f13abbad0ee855ada027e233e5bc570297e"),
    ("nexaweave_execution", "migrations/native_runs_0004.sql"): (3322, "763537b1d4416c3db05c1694199c765edd087cba9c7ce2060f4cc8ee3b68d4fc"),
    ("nexaweave_storage", "migrations/0008_report_reviews.sql"): (4000, "e6d2a8815b6daf960df5782336e22a31360a754b294553a918afbe927590d0fd"),
    ("nexaweave_storage", "migrations/0007_investigations.sql"): (1951, "86c122a4ac826bac5e873845b1a653cbdf2fe65074678b2e5ed1a0ae63f6fe5e"),
    ("nexaweave_storage", "migrations/0006_source_documents.sql"): (3036, "7ead3968932099d1db76d568cfc8a2bd6b53663dfef1dbf5d2c618370ebc8e8c"),
    ("nexaweave_execution", "migrations/activity_0001.sql"): (2960, "8a0caa138d7552ab4ce171283f77c11ee4847f3e3fcf228ad9ee37777fac2593"),
    ("nexaweave_execution", "migrations/actor_0001.sql"): (3545, "9a0ce1f9ace4825e03f5f3dcb45d55061aad086cd3223a87451e261c69affd07"),
    ("nexaweave_execution", "migrations/0002_spending.sql"): (4448, "d55f85d5d0312f312bdf2afbbfb19c892054d04659a8d5d34ed21f1fb963010d"),
    ("nexaweave_storage", "migrations/0005_legacy_reports.sql"): (
        625, "da7d403a9bfa907a08e951b4b15a3cb24864db4656e69292855552b5cd057b28",
    ),
    ("nexaweave_execution", "migrations/preparations_0002.sql"): (
        492, "2e8da8a6f5d82519da3cdb245bdfa453140614a87311b3b19c406c99c7e6d24f",
    ),
    ("nexaweave_execution", "migrations/native_runs_0003.sql"): (
        1608, "e68d365e7398ba1d520906af69961c6b14bddee35ba5e5ebebb7f9a550701015",
    ),
    ("nexaweave_execution", "migrations/native_launch_0003.sql"): (
        4641, "0ab6321d7e3fed751cdaec95b8afd48b7e4f26a1237cb699deef04df07fa1a95",
    ),
    ("nexaweave_execution", "migrations/native_launch_0004.sql"): (
        5888, "894c71fd96c46afe00882c6ddbc0d276ae1e8c88f9b14053b6a402bfb061881b",
    ),
    ("nexaweave_execution", "migrations/native_launch_0005.sql"): (
        7593, "cc28af24d05cc16f013fdc33bba83d47f11ba601006b96f9bdbf0bafa6fbc167",
    ),
}
DRIVERS = {
    "nexaweave_storage": (
        ("transfer_journal.py", 2814, "cd3528c214192a06d5aa4f86e7838912a74d928905e8e1379acb324c53f38d16"),
        ("portable_ready_projection.py", 12608, "b7462d61eee7b351b3a158207e7dd2fb7dc461af716897faa04134a6c589f4a6"),
        ("portable_ready_material.py", 21500, "5fe9217dd6ab65259e8a6ffd9e6da5c8c23bde593510995cd4d3664552f7176a"),
        ("portable_legacy.py", 18462, "b52e9f853f6ccee7c257bf4423bec6b9adc6b34f0b9700205e61af0afae10098"),
        ("portable_documents.py", 15118, "4ce07f3c5b6710bc96d2094ea0aac49e1e6313fdb5d703cf13cb973e91cfa1d4"),
        ("report_reviews.py", 14149, "9935d166ecfaabc7d0ea7da2a8ec684f2d7e8e14dd486d319a32bf3016c00acb"),
        ("original_pdf.py", 447, "2de9057dc15e53eec58eeb2115ee63cc346cda6bfc58fc2d3529f179921c4905"),
        ("document_docx.py", 15396, "b479244344eb61bfce5cd6d72ed6964b330793948a339207096168a08220cb4d"),
        ("document.py", 5714, "c73162d96cf7dc1f4670f3ad1cfa58973021a17572e802d09d813e73fc550036"),
        ("source.py", 25045, "7a5f70c713a7aefb83c0bcb33c7db14c7a71bc26e8ed26c45e8416642dcd5493"),
        ("pdf_layout.py", 7181, "171062c963b2fae83c94e7894ef95631ed09e10cde8512a75dfd40b786af607a"),
        ("pdf_ocr.py", 8462, "d811a32c3f56954fe2b64a34f5dea279a6a5b87feaf678d206f0957c8a9fd541"),
        ("pdf.py", 7695, "ed26443e42f66caf71d22ba8a0886fb93aa2d698337776d9d1abde189814cda9"),
        ("store.py", 13637, "79d0dadfb40e2a8fedf0e4cad3197612f129974bb172c2aa03c6b8f1043c5fef"),
        ("__main__.py", 11634, "401c434163982ebee95aa7c81f761297109cc33c3e339b0c5fc7e20dadb60588"),
    ),
    "nexaweave_knowledge": (
        ("native_observation_event_bootstrap.py", 12582, "5baab4181297f4a841cb5fb4313812ffb910cc5122ad2bac52debf97663caa8e"),
        ("graph_channel.py", 6160, "32b9c708362126c5f8bc857c1bf9512d292ac8f81bda67ccdd15278ea392f339"),
        ("graph_service.py", 7143, "188f2528cb7d22117d6757387facebe2914e685f37538388152658669f52b7ce"),
        ("read_runtime.py", 7776, "9e646a82aed3ef7103187f5f1776f2041daaa619e6c72cc8544610b784c02d32"),
        ("project_access.py", 4598, "4c2862f4ec52839505c59f41f7877300fa123626e3dac3093ad194b1bf5b8a99"),
        ("portable_ready_episode_read.py", 8298, "7c78166d5d335429fc005adc08e7b6cb418dc1d3deb367713f3622f1695d3a3c"),
        ("graph_page_provider.py", 3465, "7499b0e7bb3ea4b724ca53c5e0ceaf44c814b5fa588e15709eefba2580cb742d"),
        ("investigation_history.py", 17942, "6fac08ecf731b9ecbd6c0010fc09b1c26aef2580ee65051889f4db136a845d29"),
        ("investigation_rank.py", 14846, "1dd3cac79249830869e98bd4e3d6cadc1e18ed35ee9c38cc9177656b2cd27f3c"),
        ("investigation_models.py", 3242, "56338cf47ddac2b0729f684b265c3553938c610324b2e97cc138e3e25701ed8c"),
        ("investigation_contract.py", 2738, "41a71e5cb3fdcb0ee16e53e690dc196936bc38e5e7fd11faeae8d72bf380cffb"),
        ("investigation.py", 16883, "511b63e21490ee3b9a4838453a346d786c456a5ca844f1d29d6b47d1c5507547"),
        ("source_validation.py", 4329, "44118e9367d9caf97d99a16fe4d96f2972b4e3b8ad7f244344da16210ac8df90"),
        ("source_library.py", 21201, "2709bf31bad11238ebe82a46cac7e624b92f3e94781170ecc9b0d997711ca8d5"),
        ("passage_research.py", 7089, "918800f5a89100f64c8c514bb24704456facb9ca3c47532e049b95e0d3f8d7b2"),
        ("source_bridge.py", 12025, "83978fe4162577a6fa26e9028850c655118b1eb04519ae5f0d5511462db22238"),
        ("research_contracts.py", 13168, "f8dc241b92995b0448d2f63e7e64447c24461688f0e5fbd7a591f7b0d8881f97"),
        ("research_cli.py", 3152, "d70e02567e025c7c14e2360dadaa8fea8de43c56ee4cfd4fd718323ec7be3d27"),
        ("ingestion_recovery.py", 10539, "039f4baaf1bb070cb0c13e4c850d3068d66a5acb5a90c80b491925d38d76c3ff"),
        ("evidence_research.py", 26690, "19e08a45c366162cddcf0509bf530cd83516c14ad6fe4626464672329640a687"),
        ("evidence_dispatcher.py", 7997, "0f9759a4e82587ab3223ddec22bb8de5a5f683a939133f22019c73d069473ba2"),
        ("operations.py", 35987, "58a5d0285deac764e6abfb4f2e3baaca6387b93c73897d7422d9ecb4ece9867d"),
        ("provider.py", 29997, "7b12a3b328f26376941e9a77bb8d6a90d90064cae28bb99ff948ec4390157aae"),
        ("provider_metering.py", 10840, "c209d0028090376d82aecf6bc9460361ea28e4caa773f8b56abcffc0b29ac441"),
        ("source_ingestion_host.py", 27626, "4cb25e4662734796f92204cf553807f0b32571b350d650b6bb39f3fe4c9f9682"),
        ("activity_graph.py", 12593, "80c5199526632d30e912f020a45fc90b50b2490c1576cd8f3e6c32e60993e0f6"),
        ("source_ingestion_bootstrap.py", 2856, "97ecf0e0872564428a3345739b457bf0d8b1549b284e46a1cd4c2dd72871f4f3"),
        ("bindings.py", 6586, "ec2a023aa08815eec80e23f756e5436d7fa16f5debc03e481f5644f3629c90f1"),
    ),
    "nexaweave_execution": (
        ("operator_bootstrap.py", 9789, "5a9976dee95c927d0be3773688fbc90b3b8e4b726307ab3b3125e78d0e894abc"),
        ("controlled_store.py", 5292, "3e4d5719bd147387f51771877ff868bfbdfe6ec91110676bb921d907be21a846"),
        ("native_run_contracts.py", 12889, "3b52751a93808826b16f1e9f42b5b3ff4177875bdd029a6e4db97baf5123f5d4"),
        ("native_reddit_checkpoint_binding.py", 6920, "51b30317e73897df4324efda97290795afbc8709f9addeb26d8f3e6b0fdefcf2"),
        ("native_paired_checkpoint_binding.py", 10197, "1cb158f74239b07b7990ec8473b96d5d079fe6ccfc4d7caa33efc13c27b47fd2"),
        ("spending.py", 27514, "445429cd91cded6d3b0b25e3c36cb44fa5a0c1202c63fe96d860061c4a91ee2f"),
        ("metering.py", 6309, "865425ab89f0c019152d37000d8280a09dd4e06db14d07e3b6dd41c15090bdb6"),
        ("spending_admin.py", 8928, "30936f698e7b5b6acd97dbf92ec476c91afc0b81d35ee74c59af4863b2602605"),
        ("budgeted_ingestion.py", 15346, "0996c40530be2b678f55d7aba321e31050018ccedb52e6dfe3e3e5a2527e975e"),
        ("budgeted_native_supervisor.py", 2704, "34a42a89e5fc017d15979a7ea58be670a960fddf3ea864972d298ba8c8066474"),
        ("budget.py", 28810, "b614028849ea7959d7f68afba8dbcb4a579143665401b0faa558dd4525af612d"),
        ("preparation_store.py", 71604, "0f677f0e0e8a0f59f047e81e45e70b31a5a89eae5b24b05bdf7959a775cc81b8"),
        ("native_run_store.py", 32856, "e2955e4f44b72ad2b95832979551641159cc4ae1180512a2dfd679bf8adcf83e"),
        ("actor_store.py", 18133, "3e8ae1143d05188b2fa2e4b86609e0b34fbcf0f64872b1b2bcee7ac5be792fc1"),
        ("actor_contracts.py", 6617, "5c9999fcf46f9bc2e2f6413020603101e6079fe74743bcc8f93f5acdfdd0f234"),
        ("native_launch_contracts.py", 13455, "b4dc319209c2ce7a7324dbcdb4f2114b9f8b2648880217f963cf43eaa795cbd5"),
        ("native_process_driver.py", 23157, "07310c17d6ffba38ccd9c36028ebfa88c1f7292d30bf322b75176ce08ddaaa70"),
        ("native_process_worker.py", 11167, "1ad5ef814b12a39d601e7f02759b28513e878b08787ed58f8bd1ef72fd28894f"),
        ("native_isolation.py", 2489, "f54f6aed6a91aa74bdbac214c8024f778370226b69b50f69b7009fd86b0fa5d8"),
        ("activity_journal.py", 54182, "d7f2bf7341af0b34a8223e039d0201079b932281a27379023320f7643d9f583b"),
        ("report_contracts.py", 29629, "26bde469446b503b5dca5888dff5e309d86d00dbab15cd03f5b59915df5510c3"),
        ("followup_contracts.py", 29828, "287285e76cef3928b3aea8977692366166a2d702b0aa76e84db15cbdc1ba59fd"),
        ("native_launch_store.py", 60367, "af0208efb64ce396a91350780836f6e9367e8a455c95a8a0e64137421a9d2698"),
        ("report_store.py", 29029, "35816bb7aa9793de724d24f9474192bd9bf0a469cf81a0021c90c65e027481a3"),
        ("followup_store.py", 38468, "ec6a9bd67cea0dd3f786eaeaff3a80723309369a5cc38adee2c330a115bf5c0a"),
    ),
}
STARTUP = (
    ("backend/app/services/transfer_service.py", 9702, "92b8a203368e82fe0196b184e19489bdc147c62b99712a563293011ce8d3e2e7"),
    ("backend/app/services/graph_authority.py", 1887, "e6d2d1358a6938fcfab5ea607adced1f0949bc84f1531c90347b57d528216f1e"),
    ("backend/app/services/managed_postgres.py", 11664, "52400df8636a349a9cc086d5476d44588ebe67cc5a89edf130215cb622150c4f"),
    ("backend/app/services/managed_imports.py", 1317, "374e23a7cc34c3988abe35221a2b87fddff95691a90d9ed89786a8133cc279f9"),
    ("backend/app/transfer_api.py", 5337, "11d099402e6bde03800843cf63118bd30972e26c1a409b3af895f5aed7d3bfad"),
    ("backend/app/services/transfer_graph.py", 12373, "9f11abf901c32214179cd4a3d702810e2f6d9cb969abababb93807a897b162b8"),
    ("backend/app/services/research_transfer_cli.py", 5438, "63c511a83a1bb7fe0b50680bee976e45539e79b35dc6ac7c910747dc6b77f2e5"),
    ("backend/app/services/research_transfer.py", 18887, "2c45e5e29bca399ea619c61d11941e55a7b57a0dc45bacd44be0b3d140edcf9d"),
    ("backend/app/services/research_package.py", 12195, "e7aa94d419cd7dd6a243bd21a879bb9f8ba9836c2ba43a288431c2e2fe536cd3"),
    ("backend/app/services/portable_ready_restore_cli.py", 17255, "3ac3754716e2622bae3e839a5a6621bfd1ca56527c737de3e8925cf6b7988dbf"),
    ("backend/app/services/portable_history_rows.py", 10724, "9a9d0a860100ae08ec76da010279e7033cbd6c7d64b687da731cfe5a34ee511e"),
    ("backend/app/services/portable_history_research.py", 15202, "5617990df8af6ab008921eb96f6cb6afb196c1f874611af2220e7a3af3a3ed0f"),
    ("backend/app/services/portable_history_native.py", 17764, "8428bd3b7c8ee762d76602632b76b2f14815448a01d143d22d7a601833b2ba09"),
    ("backend/app/services/portable_history_files.py", 12362, "5395def7a46c46c72bbdb3844e81568c55d0f00ad34bb7541db437f66f6c9335"),
    ("backend/app/services/portable_history.py", 15504, "67ed1168e9cd92f4ca59737094e866787c436c548af1b6e0eeb5de492dcf9046"),
    ("backend/app/services/experiment_variants.py", 8838, "162db93f2302704254c7604583d0426a837198d27ad0bd94e9cc7e5e5811948f"),
    ("backend/app/services/controlled_report.py", 40784, "377c290fe4ea4a8ea100fc77d612c0d403cee279b491131283b5c2fdce707be6"),
    ("backend/app/services/controlled_experiments.py", 18729, "ff79a3a460954abd1589532fe5402af6a40559f709ceae8e88439ec235883156"),
    ("backend/app/services/experiment_report.py", 21859, "cf8e3d2ddb08b270287e0c49385b9ad51092f12d74af5870804a3bea07072371"),
    ("backend/app/services/experiment_projection.py", 5075, "9af6e13c47347186a8055e46cc5be7f8e751fd6275e7fadca25a0a942213aa2f"),
    ("backend/app/services/native_reddit_observation_reader.py", 4384, "b01012de6d47c5717b2e88a0ca37abb92d4b3f8074b5ed03f8d8f341ece7da65"),
    ("backend/app/services/native_paired_simulation.py", 23559, "80094a4558edb88de4147dc3122bd762335cb796388896b5df304b36320d2f93"),
    ("backend/app/services/native_observations_client.py", 24502, "02931b24592e317dfad8293a96d00ae5e6e88c92ec2f303d463eeae3bf33ff67"),
    ("backend/app/services/native_interventions.py", 2779, "e9287b38641ce087af7d5660846567caf7e61d73669ae8401b69feaac2efff0b"),
    ("backend/app/services/experiment_recording.py", 37025, "e75bebdb4916f6db407477ba0955fd9ead9420776ae032482cdafdbb14cb5bb9"),
    ("backend/app/services/checkpoint_history.py", 23872, "35449763f5fe8713dfe6eb056cdbe35740c7f7daee765b6eb652fdb7a753537c"),
    ("backend/app/services/review_research.py", 41110, "1612f9f713ed453ea4eb69cba21f8a9d864e48337e584a8ecb09962832c40758"),
    ("backend/app/services/review_artifacts.py", 6744, "2c92961d36947b039ba2ad1e51eb29d4b9fef236544addb0d99940a037903da1"),
    ("backend/app/services/report_reviews.py", 16776, "498ef0085f4a2087cd1413b4deadf432b564bc0dc0f39adc1088024f556199a7"),
    ("backend/app/services/investigation_validation.py", 5503, "c7cbc21ef6bd9bff2a7e52c418d5a1b24406d9ceff03614e34a2a510d13d4c4d"),
    ("backend/app/services/investigation_report.py", 18436, "7262018822efa2293ad4bb38d2f74a2a1335e6afa124d32effaac9279088ca27"),
    ("backend/app/services/prepared_profile_inspection.py", 33905, "332a34cdd0481bed86ddb25634e0698b6016a121a19b34caaba292943ca07787"),
    ("backend/app/services/simulation_config_generator.py", 44876, "cfd61c47082b734ebfddeb8b0a42290f8430999b93d9ad5b9645968ca5a2a7fb"),
    ("backend/app/services/preparation_dependencies.py", 5535, "2b947e86fce49789fd71aed9b67e189adf7e5d68190fd10eb227868a90240d24"),
    ("backend/app/utils/ocr_review.py", 8312, "9da9e8bca497111c625fb923ecbdd60ffcca8c074415106ad27c13c9cb444a77"),
    ("backend/app/utils/ocr_contract.py", 6569, "8c4997a04666e082dd87075d83951ff0083f48c4b09cf028411cf8775b80ca8a"),
    ("backend/app/utils/parser_worker.py", 6690, "9bef3ea94b625331739ce86f58af0ae7820a0b18e5c8d0a5be01740209c6c5ea"),
    ("backend/app/utils/parser_process.py", 16096, "2da0c235fd2c1f4d437a0509d9a05ee223206d8a4464616ae1bb3e2374254872"),
    ("backend/app/utils/file_parser.py", 41416, "68c4aef43bfc808d5e0d045931827771fa6bfc20833aa767c98b1ef0e79fadb4"),
    ("backend/app/source_library_api.py", 7737, "e5e78009a6a4cef7a2d3998f56db24cc479a99398744210d67319616e61e0cfc"),
    ("backend/app/source_ingestion_api.py", 6394, "bdc220217ad0c76b2f640392d2dfd7c7019538bd045b60aace8134a088c6063c"),
    ("backend/app/services/report_windows_child.py", 6359, "2a8bd6d2668f49ac3a188286d19cadcd88c40434c40733410e22b3fe8d562095"),
    ("backend/app/services/report_process.py", 40300, "f26a05871c8edbd300a6467ddc97223086a12f9facced5bf44fe197318ae5225"),
    ("backend/app/services/report_agent.py", 122866, "e75337af4e7ec4471d221329118416c54f31c1d552f650c09067863bd8819099"),
    ("backend/app/services/knowledge_source_facade.py", 18039, "95b7f873d1bc569e58dd17ef23e2f1f0ad62e4fafffbcc14954f6854b8b4b2ec"),
    ("backend/app/services/knowledge_source_client.py", 43802, "a3c5ae6b67191389ab96e0b120c247511a2d95b3d42db38f5220f2cc9c0428c7"),
    ("backend/app/services/knowledge_ingestion_client.py", 20549, "08e200f41705ac6da5795c167e03ec2357c8fe306960bbd421e4b26cfa31fb87"),
    ("backend/app/services/knowledge_evidence_facade.py", 15992, "bab90b39a6598de69004df0c7f162b0c58c7da98d77c4536201c809017d1214c"),
    ("backend/app/services/knowledge_evidence_client.py", 10560, "e65619f07996f2163a9baef771518ffdf465c4cb9ead1574e50cbe11c4500f59"),
    ("backend/app/services/connected_followup_context.py", 5776, "395e73002d908c23fc771eda3cb2e31719fa10ebdfddd93771304f5e6ff2fcad"),
    ("backend/app/services/project_access.py", 6305, "9e8fc375497bbbe16c8763cae2747ce1167e4d541e9ad95b117c947e6f7341be"),
    ("backend/app/connected_report_api.py", 6017, "c0da1226c2452607805d9871569bea7ae591939239c3e4cfb6073913c1dda254"),
    ("backend/app/connected_followup_api.py", 5753, "30f4e1c8423b78b9de4107d843527926b3620fbeff2feee2682b191640e5f0f3"),
    ("backend/app/services/quality_results.py", 8249, "9e8424d65c0ddf5d026973fa3b838f7c7063c00a7e84763fbfc191313f256ab8"),
    ("backend/app/knowledge_read_app.py", 20161, "67c7947c8a25343ba9e6e1354e6948e95c3a4ba27df40afb407d2caae2ffa660"),
    ("backend/app/api/graph.py", 46126, "20817a6d4c5feec2b7c4b8190bd17394d7ac89bdf1810100346982e8e5e33f9e"),
    ("backend/app/services/report_gateway.py", 10386, "3009157f6f513e90d7f6a34ac973268ec5fd4bf8221549feca2e67fb9ec24b32"),
    ("backend/app/services/research_transport.py", 8579, "04418ee2a9f7e5acd1a7938c0e266723e409023b20db6321ec3a26ffbd64052b"),
    ("backend/app/services/native_metering.py", 16099, "9602fb97783b7d1349f7005e00d8e84ab4c506a89d805ac753d2d79b842c9396"),
    ("backend/app/services/durable_followup_host.py", 25655, "118af382206e9a52d956c060683afb5866a6795712dacfea2c30a8c4216fae3e"),
    ("backend/app/services/durable_report_host.py", 21548, "062b0e007c6d87dd7568460fa3b0e328c54561f116882d82af1cbf45d6423a1f"),
    ("backend/app/services/durable_native_launch_host.py", 59764, "a5d5f7b670af66940c493fb514b883b1bb3373d3b32a65e3bbf8ec55d74c16fb"),
    ("backend/app/services/durable_preparation_host.py", 62918, "a580decf344bfc3c8d84532a129cc6aef78aa9ae219b14bb2e41843d8b58b53b"),
    ("backend/app/services/evidence_challenge.py", 15319, "feb58fa996518405141158c13ef94a98d343b9aaac5bbdbb1f98354744ca2a00"),
    ("backend/app/native_launch_api.py", 8169, "2ea99e3b38bbecce135dc04daa9db968b158cd7a8f31ba4c6f146eddc1cd4336"),
    ("backend/app/services/actor_operations.py", 18368, "b02a85ed40774d45be1470a39d0a511d61d986e18a6745db2591d2ff65820e83"),
    ("backend/app/services/actor_allowance.py", 8426, "be486cb409ab9b13674cf04919cf35d6448f4ef7075913088535b50b5a1b889a"),
    ("backend/app/services/actor_owner.py", 9152, "1553fe533ae0b0ccc5a38274f8ae5c155c819be64aeae5837394a6cbd56941ab"),
    ("backend/app/services/actor_protocol.py", 5493, "cd74800886fe9ad4db964d2131205759f77ce3f1673d38ffafe4aa7395305852"),
    ("backend/app/services/actor_artifact.py", 4316, "e6fb34d75e76dc4d3fea944b530a47fd16ce8edf4d773253b2dcbe481ca06d0d"),
    ("backend/app/services/native_actor_boundary.py", 8600, "767468ed36253e8fb6981e37ba1eadf4eeb601da85a758c1be589d12ea0e70f6"),
    ("backend/app/services/native_actor_trace.py", 2482, "4c77b01370ebc29307f8a9323b0d83981b08c661e1387c8630e2231c3b4c526b"),
    ("backend/app/services/native_actor_restore.py", 12362, "5d7f025f94a8d966c9e3095c55a6baeb7ce1456c020129102280fc0c6d142974"),
    ("backend/app/services/native_actor_context.py", 7286, "39f3b34e72644d9cda36222f20539c95f14e4664c225293653fd0d3d1410852a"),
    ("backend/app/services/native_launch_facade.py", 2776, "ca2020bd475a7acb305500094b98557fb6379041b0a043e1b4ec6f52041cecde"),
    ("backend/app/services/native_launch_client.py", 15651, "c26f689bec797c4242fa73d41fb51a7a095c8c83b55f3044843eff9b6b70c0fc"),
    ("backend/app/services/native_simulation.py", 52369, "88fa09292cf30a97b2e58af443faf88958e776fecd7f681526243732dd92a71a"),
    ("backend/app/services/activity_channel.py", 4394, "622b39e13326f763c0c86f1c91b145987fa498bede796ba28ddb1534bb822048"),
    ("backend/app/services/activity_report.py", 5683, "dd8b9a7ccfca19ea10b694cf0403f5001f31101db0bcd156d16452a1acb0c129"),
    ("backend/app/services/run_activity.py", 13411, "45ff140094451cd256a51edbf4face49c2222eeda8e04999b07b3b866815802b"),
    ("backend/app/services/feed_policy.py", 4380, "05e78b760f14fdb34ebb50cecff889b20c3408ed58c1da35d12d342924c41e9c"),
    ("backend/app/services/connected_report_context.py", 34413, "ac088e42099f5a993bcadba7b7973acb3961c979ee60911bf033202055a0a054"),
    ("backend/app/services/connected_report_tools.py", 19465, "f3a04e2237819989b9ed71f3b3ce555dfd16e759e11d0e470f080868e998199a"),
    ("backend/app/services/followup_process.py", 29249, "f88e53de5750957473af4eecc064c9997a7c91b0bd278224f6d0aa1cad1bf54f"),
    ("backend/app/services/native_observations_host.py", 26732, "defaf3974eac2dd13ace2620ac0f549886aa6b231a98203ac4f11088112e384d"),
    ("backend/app/services/native_observations_facade.py", 3728, "f2a18644816224272a704d7209c22f7f195dacd3a5c9e98b75102589d38fb6de"),
    ("backend/app/services/native_reddit_checkpoint.py", 19546, "e407d260b8d12178326e13fd9209a30f64ff300daf24ba94f34c39dd4323a348"),
    ("backend/app/services/native_twitter_restore.py", 51399, "a385894b9a7ec7ac19ec4200843bd58755dc2a7151d9e331b5a572ec2bafe24b"),
    ("backend/app/services/preparation_client.py", 19572, "5e88b0cd41d5d1562487c3a81102e0c8e7cd4f13c26d80b72807b2d041b901e9"),
    ("backend/app/native_observations_api.py", 5798, "8a26151d8fa0e4243b4cdd9c216a569edbc5c8c3a1c749a181c8475dd2f4ad32"),
    ("backend/scripts/native_activity.py", 30577, "f0945180a36a7a9a8ec3f1971a088aae60a0d948bf64aa8aa246dcd0277ff2c8"),
    ("backend/scripts/run_parallel_simulation.py", 54618, "b994caa05dcc46fc2fd8217c92efef2ba8ee5531dfb8fbde04bd68a89b6c42d5"),
    ("backend/scripts/simulation_action_trace.py", 16118, "62ddc35a2f4f315a1bf94b66496a92d170bef0404a66eb8254b96b2ab84242c7"),
    ("backend/app/operations_api.py", 2883, "1cc49aa0e2309835ec9426b358d09f7ad563c3a1e3ca2489c7aa24d15330f2ef"),
    ("backend/app/services/recent_operations.py", 20457, "d4d008b17356c3658ba76ad4b393c9f00fe3e18806a7728c8df306cc10c16e68"),
    ("backend/app/services/managed_recovery.py", 5122, "bf8873adb98e10d9665e5605c8f8149ae378077f844c4e6358b65d0b3d58f0dd"),
    ("backend/run.py", 2925, "26353a6f0de798304d60e914a6a7008cc60c9c3394bf0b8a30bea36e38ab3d89"),
    ("backend/app/services/managed_research_startup.py", 36157, "ff4712b378b7b65f5191c7aae140175391e4b12f3bb0ae6bedb125fcd284a218"),
    ("backend/app/config.py", 4165, "3999d0579c5ca89796c42db5db6a3382bf46c7f540ba4c6df428c23038a28f72"),
    ("backend/app/services/knowledge_read_facade.py", 9515, "c4cb39e3d3fef3dee6e07c27963413a56de7edef106248804aabb4271b5dcd21"),
)
PG_HOST, PG_PORT = "127.0.0.1", 15432
PG_DATABASE, PG_USER = "mirofish_operations_test", "mirofish_fixture"


def _sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verify_pin(path, size, digest):
    if path.stat().st_size != size or _sha256(path) != digest:
        print(f"installed_readiness_pin_mismatch {path.name}", file=sys.stderr)
        raise ValueError("W8.1 source pin mismatch")


def _installed_bootstrap(*, retained_ocr=False, managed_report=False):
    """Confirm the isolated interpreter uses the reviewed wheel inputs."""
    distribution = importlib.metadata.distribution("nexaweave-knowledge")
    locator = json.loads(distribution.read_text("direct_url.json") or "{}")
    if locator.get("dir_info", {}).get("editable"):
        raise ValueError("editable knowledge installation")
    files = {path.as_posix() for path in distribution.files or ()}
    prefix = Path(sys.prefix).resolve()
    roots = {}
    for package, drivers in DRIVERS.items():
        spec = importlib.util.find_spec(package)
        if spec is None or spec.origin is None:
            raise ValueError("knowledge package not installed")
        origin = Path(spec.origin).resolve(strict=True)
        recorded = Path(distribution.locate_file(f"{package}/__init__.py")).resolve(strict=True)
        if (origin != recorded or not origin.is_relative_to(prefix)
                or "site-packages" not in origin.relative_to(prefix).parts
                or origin.parent.name != package
                or f"{package}/__init__.py" not in files):
            raise ValueError("unexpected knowledge installation")
        roots[package] = origin.parent
        source = ROOT / "services/knowledge/src" / package
        names = [f"migrations/{name}" for name in MIGRATIONS[package]]
        for driver, size, digest in drivers:
            _verify_pin(source / driver, size, digest)
            _verify_pin(origin.parent / driver, size, digest)
            names.append(driver)
        if package == "nexaweave_storage":
            names.append("legacy_report.py")
        if package == "nexaweave_knowledge":
            names.extend(("read_bootstrap.py", "source_bootstrap.py", "source_library.py"))
            if managed_report:
                names.append("native_observation_event_bootstrap.py")
            if retained_ocr:
                name = "source_validation.py"
                _verify_pin(source / name, *OCR_SOURCE_VALIDATION_PIN)
                names.append(name)
        if package == "nexaweave_execution":
            names.append("operator_bootstrap.py")
            if managed_report:
                _verify_pin(source / "report_contracts.py", *MANAGED_REPORT_CONTRACT_PIN)
                names.append("report_contracts.py")
        for name in names:
            pin = MIGRATION_PINS.get((package, name))
            if pin is not None:
                _verify_pin(source / name, *pin)
            relative = f"{package}/{name}"
            installed = origin.parent / name
            if (relative not in files or installed.resolve(strict=True) != installed
                    or _sha256(installed) != _sha256(source / name)):
                raise ValueError("installed knowledge input differs from candidate")
    for name, size, digest in STARTUP:
        _verify_pin(ROOT / name, size, digest)
    return roots["nexaweave_knowledge"] / "read_bootstrap.py"


@contextmanager
def owned_process(command, **kwargs):
    # Load the existing generic owner in either locked interpreter without
    # importing Flask or the application on the knowledge side.
    spec = importlib.util.spec_from_file_location(
        "_installed_readiness_owner", ROOT / "backend/app/utils/owned_process.py",
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    owner = helper.OwnedProcess()
    try:
        process = owner.start(subprocess.Popen, command, shell=False, close_fds=True, **kwargs)
        yield process
    finally:
        owner.stop([])
        if not owner.closed or (os.name == "nt" and not owner.tree_empty):
            raise RuntimeError("W8.1 process owner did not close")


def _managed_requested():
    selection = os.environ.get(MANAGED_SELECTION, "0")
    if selection == "0":
        return False
    if selection != "1" or os.name != "nt" or os.environ.get(MANAGED_ADDRESS) != MANAGED_FIXTURE:
        raise ValueError("managed readiness requires the approved Windows Temporal fixture")
    return True


def _child(*, managed_requested, retained_ocr=False, managed_report=False, managed_retained_native=False,
           managed_protected_native=False):
    if not sys.flags.isolated:
        return 1
    from tools.run_unit_tests import LoopbackOnlySockets

    guard = LoopbackOnlySockets()
    guard.install()
    try:
        if _managed_requested() != managed_requested:
            raise ValueError("managed readiness selection did not reach the child")
        if os.environ.get(RETAINED_OCR_SELECTION, "0") != ("1" if retained_ocr else "0"):
            raise ValueError("retained OCR selection did not reach the child")
        if retained_ocr and (os.name != "nt" or managed_requested):
            raise ValueError("retained OCR requires the ordinary Windows launcher")
        if (os.environ.get(MANAGED_REPORT_SELECTION, "0") != ("1" if managed_report else "0")
                or managed_report and (not managed_requested or retained_ocr
                                        or not os.environ.get("KNOWLEDGE_TEST_PASSWORD"))):
            raise ValueError("managed selected event report requires owned Windows Temporal and Neo4j")
        if (os.environ.get(MANAGED_RETAINED_NATIVE_SELECTION, "0") != ("1" if managed_retained_native else "0")
                or managed_retained_native and (not managed_requested or retained_ocr or managed_report)):
            raise ValueError("managed retained native shutdown selection did not reach the owned Windows child")
        if (os.environ.get(MANAGED_PROTECTED_NATIVE_SELECTION, "0") != ("1" if managed_protected_native else "0")
                or managed_protected_native and (not managed_requested or retained_ocr or managed_report
                                                 or managed_retained_native)):
            raise ValueError("managed protected native Start selection did not reach the owned Windows child")
        ready = _installed_bootstrap(retained_ocr=retained_ocr, managed_report=managed_report)
        from psycopg.conninfo import make_conninfo
        import pytest

        os.environ.update(
            KNOWLEDGE_PYTHON=str(Path(sys.executable).absolute()),
            KNOWLEDGE_BOOTSTRAP_SCRIPT=str(ready),
            PROJECT_STORE_POSTGRES_TEST_DSN=make_conninfo(
                host=PG_HOST, port=PG_PORT, dbname=PG_DATABASE, user=PG_USER,
                password=os.environ.pop("PROJECT_STORE_TEST_PASSWORD"), connect_timeout=3,
            ),
        )

        if managed_protected_native:
            case, witness = MANAGED_PROTECTED_NATIVE_CASE, MANAGED_PROTECTED_NATIVE_WITNESS
        elif managed_retained_native:
            case, witness = MANAGED_RETAINED_NATIVE_CASE, MANAGED_RETAINED_NATIVE_WITNESS
        elif managed_report:
            case, witness = MANAGED_REPORT_CASE, MANAGED_REPORT_WITNESS
        else:
            case, witness = (RETAINED_OCR_CASE if retained_ocr else CASE), MANAGED_WITNESS

        class Results:
            collected = 0
            passed = 0
            skipped = 0
            managed_passed = 0

            def pytest_collection_finish(self, session):
                self.collected = len(session.items)

            def pytest_runtest_logreport(self, report):
                if report.when == "call" and report.passed:
                    self.passed += 1
                    self.managed_passed += report.user_properties.count((witness, "passed"))
                self.skipped += int(report.skipped)

        results = Results()
        # Pytest owns the new leaf. Its parent is exclusive even for direct
        # isolated child invocation from a directory with existing fixtures.
        case_root = Path(tempfile.mkdtemp(prefix="nexaweave-readiness-cases-"))
        status = int(pytest.main([
            "-q", "-o", "markers=postgres: approved disposable PostgreSQL",
            "--basetemp", str(case_root / "cases"), f"{TEST}::{case}",
        ], plugins=[results]))
    except (OSError, ValueError, KeyError, importlib.metadata.PackageNotFoundError):
        print("installed_readiness_preflight_refused", file=sys.stderr)
        return 1
    finally:
        guard.restore()

    if (status or guard.blocked_attempts or results.skipped or results.collected != 1 or results.passed != 1
            or results.managed_passed != int(managed_requested)):
        print("installed_readiness_qualification_incomplete", file=sys.stderr)
        print(f"Installed readiness case evidence retained in {case_root}", file=sys.stderr)
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--managed-child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--retained-ocr", action="store_true", help="qualify the ordinary Windows OCR launcher")
    parser.add_argument("--managed-selected-event-report", action="store_true",
                        help="qualify the enabled managed report for one restored event")
    parser.add_argument("--managed-retained-native-shutdown", action="store_true",
                        help="qualify managed shutdown with one running owned native child")
    parser.add_argument("--managed-protected-native-start", action="store_true",
                        help="qualify protected Start and cancellation through the installed managed launcher")
    args = parser.parse_args()
    if args.managed_retained_native_shutdown and (args.retained_ocr or args.managed_selected_event_report):
        parser.error("--managed-retained-native-shutdown requires its own case")
    if args.managed_protected_native_start and (
            args.retained_ocr or args.managed_selected_event_report or args.managed_retained_native_shutdown):
        parser.error("--managed-protected-native-start requires its own case")
    if args.child:
        return _child(managed_requested=args.managed_child, retained_ocr=args.retained_ocr,
                      managed_report=args.managed_selected_event_report,
                      managed_retained_native=args.managed_retained_native_shutdown,
                      managed_protected_native=args.managed_protected_native_start)
    if args.managed_child:
        parser.error("managed child flag requires isolated child mode")
    try:
        managed = _managed_requested()
    except ValueError as error:
        parser.error(str(error))
    if args.retained_ocr and (os.name != "nt" or managed):
        parser.error("--retained-ocr requires the ordinary Windows launcher")
    if args.managed_retained_native_shutdown and (
            not managed or os.environ.get(MANAGED_RETAINED_NATIVE_SELECTION) != "1"):
        parser.error("--managed-retained-native-shutdown requires owned Windows Temporal and explicit fixture selection")
    if args.managed_protected_native_start and (
            not managed or os.environ.get(MANAGED_PROTECTED_NATIVE_SELECTION) != "1"):
        parser.error("--managed-protected-native-start requires owned Windows Temporal and explicit fixture selection")

    neo4j_password = None
    if args.managed_selected_event_report:
        neo4j_password = os.environ.get("KNOWLEDGE_TEST_PASSWORD")
        if not managed or args.retained_ocr or not neo4j_password:
            parser.error("--managed-selected-event-report requires owned Windows Temporal and Neo4j")

    from tools.run_unit_tests import _unit_environment

    password = os.environ.get("PROJECT_STORE_TEST_PASSWORD")
    backend = Path(os.environ.get("NEXAWEAVE_WORKBENCH_BACKEND_PYTHON", ""))
    if not password or not backend.is_absolute() or not backend.is_file():
        parser.error("fresh owned fixture password and locked backend interpreter required")

    directory = Path(tempfile.mkdtemp(prefix="nexaweave-installed-readiness-"))
    env = _unit_environment(directory)
    for key in list(env):
        upper = key.upper()
        if (upper in {MANAGED_SELECTION, MANAGED_ADDRESS, RETAINED_OCR_SELECTION, MANAGED_REPORT_SELECTION,
                      MANAGED_RETAINED_NATIVE_SELECTION, MANAGED_PROTECTED_NATIVE_SELECTION}
                or upper.startswith(("PG", "KNOWLEDGE_", "LLM_", "OPENAI_", "DEEPSEEK_", "ZEP_", "TEMPORAL_"))):
            env.pop(key)
    if managed:
        env.update({MANAGED_SELECTION: "1", MANAGED_ADDRESS: MANAGED_FIXTURE})
    if args.retained_ocr:
        env[RETAINED_OCR_SELECTION] = "1"
    if args.managed_selected_event_report:
        env.update({MANAGED_REPORT_SELECTION: "1", "KNOWLEDGE_TEST_PASSWORD": neo4j_password})
    if args.managed_retained_native_shutdown:
        env[MANAGED_RETAINED_NATIVE_SELECTION] = "1"
    if args.managed_protected_native_start:
        env[MANAGED_PROTECTED_NATIVE_SELECTION] = "1"
    env.update(
        PROJECT_STORE_TEST_PASSWORD=password,
        NEXAWEAVE_WORKBENCH_BACKEND_PYTHON=str(backend),
        NEXAWEAVE_W81_INSTALLED_READINESS="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        GRAPHITI_TELEMETRY_ENABLED="false",
    )
    try:
        command = [sys.executable, "-I", "-u", str(Path(__file__).resolve()), "--child"]
        if managed:
            command.append("--managed-child")
        if args.retained_ocr:
            command.append("--retained-ocr")
        if args.managed_selected_event_report:
            command.append("--managed-selected-event-report")
        if args.managed_retained_native_shutdown:
            command.append("--managed-retained-native-shutdown")
        if args.managed_protected_native_start:
            command.append("--managed-protected-native-start")
        with owned_process(command, cwd=directory, env=env, stdin=subprocess.DEVNULL) as process:
            result = process.wait(timeout=360)
    except subprocess.TimeoutExpired:
        print("installed_readiness_timeout", file=sys.stderr)
        result = 1
    if result:
        print(f"Installed readiness private diagnostics retained in {directory}", file=sys.stderr)
    elif args.managed_protected_native_start:
        print(MANAGED_PROTECTED_NATIVE_WITNESS, flush=True)
    elif args.managed_retained_native_shutdown:
        print(MANAGED_RETAINED_NATIVE_WITNESS, flush=True)
    elif managed:
        print(MANAGED_REPORT_WITNESS if args.managed_selected_event_report else MANAGED_WITNESS, flush=True)
    return result


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
