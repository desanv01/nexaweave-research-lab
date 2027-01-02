"""Personal Windows launcher. Only the Tk thread touches widgets."""
from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import stat
from threading import Event, Thread
import time

from .recovery import clean, ReaderMismatch


LANGUAGES = ("English", "简体中文", "Bahasa Melayu")
ACTIONS = ("open", "reconcile", "check", "install", "backup", "verify", "restore", "upgrade", "rollback", "resume", "abandon")
BUILD = {"install", "upgrade", "restore"}
TOOLS = ("temporal", "embedding", "weights", "tessdata")
FLASH = ("flash_file", "flash_policy")
TEXT = {
    "language": ("Language", "语言", "Bahasa"),
    "task": ("What would you like to do?", "你想执行哪项操作？", "Apakah yang ingin anda lakukan?"),
    "open": ("Open Workbench", "打开工作台", "Buka ruang kerja"),
    "reconcile": ("Confirm interrupted shutdown", "确认中断的关闭操作", "Sahkan penutupan yang terganggu"),
    "reconcile_help": ("Use the same installation after an interrupted stop. Keep other sessions closed. This checks ownership, stops owned services and verifies saved data.",
                       "关闭其他会话后，选择上次关闭中断的原安装。系统将检查所有权、停止本安装的服务并验证已保存的数据。",
                       "Gunakan pemasangan yang sama selepas penutupan terganggu. Tutup sesi lain. Pemilikan dan data tersimpan akan disemak dan perkhidmatan milik pemasangan akan dihentikan."),
    "check": ("Check setup", "检查设置", "Semak persediaan"),
    "install": ("Install", "安装", "Pasang"),
    "backup": ("Back up", "备份", "Sandarkan"),
    "verify": ("Verify backup", "验证备份", "Sahkan sandaran"),
    "restore": ("Restore", "还原", "Pulihkan"),
    "upgrade": ("Upgrade", "升级", "Naik taraf"),
    "rollback": ("Return to previous version", "返回上一版本", "Kembali ke versi sebelumnya"),
    "resume": ("Resume activation", "继续启用", "Teruskan pengaktifan"),
    "abandon": ("Set aside unfinished copy", "搁置未完成的副本", "Ketepikan salinan belum selesai"),
    "open_help": ("New here? Choose Check setup first. Open starts local services and pairs your browser.",
                  "首次使用？请先选择“检查设置”。打开工作台会启动本地服务并配对浏览器。",
                  "Kali pertama? Pilih Semak persediaan dahulu. Buka memulakan perkhidmatan setempat dan memasangkan pelayar."),
    "check_help": ("Check Windows x64 prerequisites, local tools and Docker images. Leave over 6 GiB free plus space for backups.",
                   "检查 Windows x64 安装条件、本地工具和 Docker 镜像。请保留超过 6 GiB 的可用空间，并另留备份空间。",
                   "Semak prasyarat Windows x64, alat setempat dan imej Docker. Sediakan lebih 6 GiB ruang kosong serta ruang sandaran."),
    "install_help": ("Create a private installation for one project. Choose a new folder outside the source tree.",
                     "为一个项目创建专用安装。请选择源码目录之外的新文件夹。",
                     "Buat pemasangan peribadi untuk satu projek. Pilih folder baharu di luar direktori sumber."),
    "backup_help": ("Close Workbench. Save the whole installation separately from your project exports.",
                    "请先关闭工作台。整套安装的备份需与项目导出文件分开保存。",
                    "Tutup ruang kerja. Simpan sandaran seluruh pemasangan berasingan daripada eksport projek."),
    "verify_help": ("Use the fingerprint you saved separately when this backup was made.",
                    "请使用创建此备份时另行保存的指纹。", "Gunakan cap jari yang disimpan berasingan semasa membuat sandaran."),
    "restore_help": ("Restore to a new private folder. Only use a trusted full backup. Keep the original offline.",
                     "将可信完整备份还原到新的专用文件夹。原安装需保持离线。",
                     "Pulihkan sandaran penuh yang dipercayai ke folder peribadi baharu. Pastikan pemasangan asal di luar talian."),
    "upgrade_help": ("Back up first, then build and check a separate copy before switching. Keep the backup for rollback.",
                     "先备份，再构建并检查独立副本，最后切换版本。请保留备份以便回退。",
                     "Sandarkan dahulu, kemudian bina dan semak salinan berasingan sebelum bertukar. Simpan sandaran untuk kembali."),
    "rollback_help": ("Switch back only if research still matches the upgrade backup. Keep both copies if anything changed.",
                      "仅当研究数据仍与升级备份一致时才回退。如有更改，请保留两份副本。",
                      "Kembali hanya jika penyelidikan masih sepadan dengan sandaran naik taraf. Kekalkan kedua-dua salinan jika ada perubahan."),
    "resume_help": ("Finish switching to a verified copy after an interruption.",
                    "中断后，继续切换到已验证的副本。", "Selesaikan pertukaran kepada salinan yang disahkan selepas gangguan."),
    "abandon_help": ("End the pending change and keep its files for diagnosis. The active version stays in place.",
                     "结束挂起的更改并保留文件供排查。当前版本保持不变。",
                     "Hentikan perubahan yang tertangguh dan simpan fail untuk diagnosis. Versi aktif dikekalkan."),
    "root": ("Installation folder", "安装文件夹", "Folder pemasangan"),
    "destination": ("New installation folder", "新安装文件夹", "Folder pemasangan baharu"),
    "browse": ("Browse…", "浏览…", "Semak imbas…"),
    "tools": ("Local tools", "本地工具", "Alat setempat"),
    "repair": ("Change tool paths for this session", "本次会话更改工具路径", "Ubah laluan alat untuk sesi ini"),
    "temporal": ("Temporal 1.11.0 · temporal.exe",) * 3,
    "embedding": ("Embedding server · llama-server.exe", "嵌入服务 · llama-server.exe", "Pelayan pembenaman · llama-server.exe"),
    "weights": ("Qwen3 embedding weights · GGUF", "Qwen3 嵌入权重 · GGUF", "Pemberat pembenaman Qwen3 · GGUF"),
    "tessdata": ("OCR language folder", "OCR 语言文件夹", "Folder bahasa OCR"),
    "offline": ("Use cached build dependencies only", "仅使用缓存的构建依赖项", "Gunakan kebergantungan binaan dalam cache sahaja"),
    "build_info": ("Requires Node 24.14.1, npm 11, uv 0.11.25 and Python 3.11.15 + 3.12.13. Builds can download packages.",
                   "需使用 Node 24.14.1、npm 11、uv 0.11.25 及 Python 3.11.15 和 3.12.13。构建时可能下载软件包。",
                   "Memerlukan Node 24.14.1, npm 11, uv 0.11.25 dan Python 3.11.15 + 3.12.13. Binaan boleh memuat turun pakej."),
    "platforms": ("Platforms for this session", "本次会话的平台", "Platform untuk sesi ini"),
    "hosted": ("Allow DeepSeek Flash for this session", "本次会话允许使用 DeepSeek Flash", "Benarkan DeepSeek Flash untuk sesi ini"),
    "privacy": ("Flash is optional. Local reading needs no key. Generation can send content to DeepSeek and incur charges.",
                "Flash 为可选项。本地阅读无需密钥。生成内容时可能会向 DeepSeek 发送数据并产生费用。",
                "Flash ialah pilihan. Bacaan setempat tidak memerlukan kunci. Penjanaan boleh menghantar kandungan kepada DeepSeek dan dikenakan bayaran."),
    "flash_file": ("Private .env.local file · path only", "专用 .env.local 文件 · 仅填写路径", "Fail peribadi .env.local · laluan sahaja"),
    "flash_policy": ("Reviewed pricing file · optional JSON", "已审核的定价文件 · 可选 JSON", "Fail harga yang disemak · JSON pilihan"),
    "backup_path": ("Existing full backup", "已有完整备份", "Sandaran penuh sedia ada"),
    "new_backup": ("New backup folder", "新备份文件夹", "Folder sandaran baharu"),
    "folder_help": ("Browse to the parent. A new folder name will be suggested. Keep it outside the installation.",
                    "请选择上级目录，系统将建议新文件夹名称。请将备份放在安装目录之外。",
                    "Pilih folder induk. Nama folder baharu akan dicadangkan. Simpan di luar pemasangan."),
    "fingerprint": ("Trusted backup fingerprint · SHA-256", "可信的备份指纹 · SHA-256", "Cap jari sandaran dipercayai · SHA-256"),
    "owner": ("I own this backup.", "我是此备份的所有者。", "Saya pemilik sandaran ini."),
    "current": ("I checked the latest charges, holds and access rights.", "我已核对最新费用、预留款和访问权限。",
                "Saya telah menyemak caj, amaun tertahan dan hak akses terkini."),
    "isolated": ("The old installation is offline and will stay offline.", "原安装已离线并将保持离线。",
                 "Pemasangan lama di luar talian dan akan kekal begitu."),
    "confirm": ("Continue with this change?", "继续执行此更改？", "Teruskan perubahan ini?"),
    "cancel": ("Close Workbench and stop its services?", "关闭工作台并停止相关服务？", "Tutup ruang kerja dan hentikan perkhidmatannya?"),
    "stop": ("Close Workbench", "关闭工作台", "Tutup ruang kerja"),
    "return": ("Back to tasks", "返回任务列表", "Kembali ke tugas"),
    "working": ("Working… Keep this window open.", "处理中…请勿关闭此窗口。", "Sedang diproses… Biarkan tetingkap ini terbuka."),
    "starting": ("Starting local services…", "正在启动本地服务…", "Memulakan perkhidmatan setempat…"),
    "wait_one": ("Still waiting. Keep this window open. Do not start a second copy.",
                 "仍在等待。请保持此窗口打开，不要再次启动。", "Masih menunggu. Biarkan tetingkap ini terbuka. Jangan buka salinan kedua."),
    "installing": ("Building a separate copy…", "正在构建独立副本…", "Membina salinan berasingan…"),
    "verifying": ("Checking integrity…", "正在检查完整性…", "Menyemak integriti…"),
    "backing_up": ("Creating the backup…", "正在创建备份…", "Membuat sandaran…"),
    "restoring": ("Restoring data…", "正在还原数据…", "Memulihkan data…"),
    "provision": ("Preparing private project access…", "正在配置项目专用访问权限…", "Menyediakan akses peribadi projek…"),
    "activating": ("Activating the verified copy…", "正在启用已验证的副本…", "Mengaktifkan salinan yang disahkan…"),
    "closing": ("Closing safely… Wait for confirmation.", "正在安全关闭…请等待确认。", "Menutup dengan selamat… Tunggu pengesahan."),
    "ready": ("Workbench is running. Keep this window open.", "工作台运行中。请勿关闭此窗口。", "Ruang kerja aktif. Biarkan tetingkap ini terbuka."),
    "pair": ("Enter this PIN only in the local Workbench. It changes after use or 10 minutes. Use the current PIN to reconnect.",
             "仅在本地工作台输入此配对码。配对后或 10 分钟后将换码。请用当前配对码重新连接。",
             "Masukkan PIN ini dalam ruang kerja setempat sahaja. PIN berubah selepas digunakan atau selepas 10 minit. Sambung semula dengan PIN semasa."),
    "reading_only": ("Spending information is unavailable. Flash is off. You can read saved work.",
                     "暂时无法获取费用信息。Flash 已关闭。可阅读已保存的研究。",
                     "Maklumat perbelanjaan tidak tersedia. Flash dimatikan. Anda boleh membaca kerja tersimpan."),
    "local_only": ("Local only · Flash is off. You can read saved work.", "仅限本地 · Flash 已关闭。可阅读已保存的研究。",
                   "Setempat sahaja · Flash dimatikan. Anda boleh membaca kerja tersimpan."),
    "recovery_only": ("Unfinished work remains. Flash and backups are off. In Workbench, check status using the original operation ID. Do not start again. Stop Workbench to recheck.",
                      "仍有未完成的操作。Flash 和备份已停用。请在工作台使用原操作 ID 查询状态，切勿重新启动操作。停止工作台后将再次检查。",
                      "Masih ada operasi belum selesai. Flash dan sandaran dimatikan. Dalam ruang kerja, semak status dengan ID operasi asal. Jangan mulakan semula operasi. Hentikan ruang kerja untuk menyemak semula."),
    "revision": ("Revision", "版本", "Semakan"),
    "backup_origin": ("Verified backup revision", "已验证的备份版本", "Semakan sandaran disahkan"),
    "native_slot": ("Active Windows installation", "当前 Windows 安装槽", "Pemasangan Windows aktif"),
    "reader_digest": ("Verified application manifest · SHA-256", "已验证的应用清单 · SHA-256", "Manifes aplikasi disahkan · SHA-256"),
    "source_reader": ("Original reader · SHA-256", "原读取版本 · SHA-256", "Pembaca asal · SHA-256"),
    "target_reader": ("Destination reader · SHA-256", "目标读取版本 · SHA-256", "Pembaca destinasi · SHA-256"),
    "address": ("Local Workbench address", "本地工作台地址", "Alamat ruang kerja setempat"),
    "previous": ("Last step", "上一步", "Langkah terakhir"),
    "backup_pin": ("Save this SHA-256 fingerprint separately. You need it to restore.",
                   "请另行保存此 SHA-256 指纹。还原时需要它。", "Simpan cap jari SHA-256 ini berasingan untuk pemulihan."),
    "closed": ("Workbench closed.", "工作台已关闭。", "Ruang kerja ditutup."),
    "done": ("Completed", "已完成", "Selesai"),
    "failed": ("Could not finish", "无法完成", "Tidak dapat diselesaikan"),
    "missing": ("Choose a full local path.", "请选择完整的本地路径。", "Pilih laluan setempat penuh."),
    "pin_error": ("Enter the 64 hexadecimal characters saved at backup.", "请输入备份时保存的 64 位十六进制指纹。",
                  "Masukkan 64 aksara perenambelasan yang disimpan semasa membuat sandaran."),
    "confirm_error": ("Confirm all three conditions before restoring.", "还原前请确认全部三个条件。", "Sahkan ketiga-tiga syarat sebelum memulihkan."),
}


# Only these identifiers can cross the error boundary into the UI. Tool exceptions
# may contain arguments, project paths, service output or credentials.
REPAIRS = {
    "setup": (("Check the verified source, tool versions and package cache before rebuilding.",
               "重新构建前，请检查已验证的源码、工具版本和软件包缓存。",
               "Semak sumber yang disahkan, versi alat dan cache pakej sebelum membina semula."),
              "revision revision_changed lock_pin_mismatch source_incomplete windows_x64_python312_required git_required node_required uv_required "
              "uv.exe_required uv_0.11.25_required node.exe_required node_24.14.1_required bundled_npm_11_required "
              "npm_ci_failed frontend_failed backend_sync_failed knowledge_sync_failed knowledge_wheel_failed "
              "backend_interpreter_mismatch knowledge_interpreter_mismatch"),
    "path": (("Use a private local folder without links. Check the parent and its permissions.",
              "请使用无链接的本地专用文件夹，检查上级目录及其权限。",
              "Gunakan folder peribadi setempat tanpa pautan. Semak folder induk dan keizinan."),
             "unsafe_path local_path_required unsafe_store_path redirected_store_path install_location "
             "destination_inside_source access_denied file_missing"),
    "reader": (("The backup and installed runtime differ. Keep the original project and its verified reader. Do not start another writer.",
                "备份与安装的运行环境不匹配。请保留原项目及其已验证的读取版本，不要启动另一个写入进程。",
                "Sandaran dan persekitaran dipasang berbeza. Kekalkan projek asal dan pembacanya yang disahkan. Jangan mulakan proses penulisan lain."),
               "runtime_changed runtime_record"),
    "languages": (("Language files are missing or damaged. Rebuild from the same verified revision before opening Population.",
                   "语言文件缺失或已损坏。请使用同一已验证版本重新构建后再预览角色。",
                   "Fail bahasa tiada atau rosak. Bina semula daripada semakan sah yang sama sebelum membuka Populasi."),
                  "language_assets"),
    "new": (("Choose a new folder outside the source, installation and backup folders.",
             "请在源码、安装和备份目录之外选择新文件夹。", "Pilih folder baharu di luar folder sumber, pemasangan dan sandaran."),
            "occupied_target folder_exists backup_location new_backup_required external_backup_required unknown_installation"),
    "root": (("Select the original installation folder or install a new copy.", "请选择原安装文件夹或安装新副本。",
              "Pilih folder pemasangan asal atau pasang salinan baharu."), "installation_missing"),
    "integrity": (("Preserve the files. Verify the last trusted backup before recovery.",
                   "请保留文件，并在恢复前验证最近的可信备份。", "Kekalkan fail. Sahkan sandaran dipercayai terakhir sebelum pemulihan."),
                  "damaged_installation installation_changed installation_version post_install_mismatch unsupported_upgrade "
                  "directory_identity_changed directory_changed entry_changed changed_during_read unsafe_entry installation_mismatch "
                  "backup_identity incomplete_backup incomplete_store_backup store_backup_mismatch backup_changed restore_changed "
                  "restore_mismatch migration_changed_history migration_changed_graph sqlite_invalid source_changed missing_data"),
    "recovery": (TEXT["recovery_only"], "recovery_required"),
    "busy": (("Close the other session and wait for all operations to finish.", "请关闭其他会话，等待所有操作完成。",
              "Tutup sesi lain dan tunggu semua operasi selesai."),
             "already_running operations_pending active_postgres_clients sqlite_busy temporal_busy store_volume_in_use runtime_active"),
    "shutdown": (("A second writer is blocked until shutdown is verified. Wait for the other window to close. If it was interrupted, choose Confirm interrupted shutdown for this installation.",
                  "关闭未确认，已阻止第二个写入进程。请等待其他窗口关闭。若关闭中断，请选择本安装的“确认中断的关闭操作”。",
                  "Penulis kedua disekat sehingga penutupan disahkan. Tunggu tetingkap lain ditutup. Jika terganggu, pilih Sahkan penutupan yang terganggu bagi pemasangan ini."),
                 "shutdown_unconfirmed postgres_unclean_shutdown neo4j_unclean_shutdown graph_still_running listener_busy child_running process_inventory"),
    "access": (("Could not verify project access. Check the installation and project permissions before reopening.",
                "无法验证项目访问权限。请先检查安装及项目权限，然后再打开。",
                "Akses projek tidak dapat disahkan. Semak pemasangan dan keizinan projek sebelum membukanya semula."),
               "access_denied_project evidence_unavailable binding_changed allowance_invalid"),
    "tools": (("Check Temporal 1.11.0, llama-server and the Qwen3 embedding GGUF under Local tools.",
               "请在本地工具中检查 Temporal 1.11.0、llama-server 和 Qwen3 嵌入 GGUF。",
               "Semak Temporal 1.11.0, llama-server dan GGUF pembenaman Qwen3 dalam Alat setempat."),
              "temporal_version temporal_health embedding_health untrusted_runtime_file temporal_exited embedding_exited "
              "temporal_mismatch embedding_mismatch weights_mismatch"),
    "ocr": (("Select the verified OCR folder with English, Chinese and Malay data.",
             "请选择含英、中、马来语数据且已验证的 OCR 目录。", "Pilih folder OCR yang disahkan dengan data Inggeris, Cina dan Melayu."),
            "ocr_assets_missing_or_changed ocr_hash"),
    "docker": (("Check Docker Desktop and the pinned PostgreSQL 18.7 and Neo4j 5.26.35 images.",
                "请检查 Docker Desktop 及指定的 PostgreSQL 18.7 和 Neo4j 5.26.35 镜像。",
                "Semak Docker Desktop serta imej PostgreSQL 18.7 dan Neo4j 5.26.35 yang ditetapkan."),
               "docker_desktop_required docker_unavailable_or_timed_out docker_image_inspect_failed postgres_not_ready "
               "neo4j_not_ready postgres_version_mismatch neo4j_version_mismatch"),
    "space": (("Keep your backup. Setup checks for over 6 GiB free. Allow extra room for a full copy.",
               "请保留备份。安装检查要求可用空间超过 6 GiB。请另留完整副本的空间。",
               "Kekalkan sandaran. Persediaan memerlukan lebih 6 GiB ruang kosong. Sediakan ruang tambahan untuk salinan penuh."),
              "backup_space restore_space disk_space"),
    "stage": (("Resume activation if verified. Otherwise set aside the unfinished copy before trying again.",
               "已验证的副本可继续启用。否则请先搁置未完成的副本，再重试。",
               "Teruskan pengaktifan jika disahkan. Jika tidak, ketepikan salinan belum selesai sebelum mencuba lagi."),
              "unfinished_stage not_verified"),
    "none": (("Check the installation folder. This change is unavailable.", "请检查安装文件夹。此更改不可用。",
              "Semak folder pemasangan. Perubahan ini tidak tersedia."), "no_stage no_previous_version"),
    "newer": (("Keep both copies. Back up newer research before reconciling changes.",
               "请保留两个副本。在核对更改前先备份新研究。", "Simpan kedua-dua salinan. Sandarkan penyelidikan baharu dahulu."),
              "newer_research"),
    "flash": (("Open with Flash off. Review your key file and pricing expiry separately.",
               "请关闭 Flash 后打开，再单独检查密钥文件及定价有效期。",
               "Buka dengan Flash dimatikan. Semak fail kunci dan tarikh luput harga secara berasingan."),
              "flash_policy flash_tariff expiry invalid_credential"),
    "service": (("Verify local service ownership and ports. Close Workbench before pairing again.",
                 "请检查本地服务归属和端口。重新配对前请关闭工作台。",
                 "Sahkan pemilikan dan port perkhidmatan setempat. Tutup ruang kerja sebelum memasangkan semula."),
                "listener_owner listener_inventory managed_health incomplete_runtime readiness pair_failed transport_timeout transport_unavailable"),
    "unknown": (("Keep your data and backups. Check setup and consult the recovery guide before retrying.",
                 "请保留数据和备份。重试前请检查设置并查阅恢复指南。",
                 "Simpan data dan sandaran. Semak persediaan dan rujuk panduan pemulihan sebelum mencuba semula."),
                "operation_failed"),
}
ERRORS = {code: key for key, (_, codes) in REPAIRS.items() for code in codes.split()}
STAGES = {
    "source": ("Source", "源码", "Sumber"),
    "bundle": ("Browser files", "浏览器文件", "Fail pelayar"),
    "lock": ("Installation lock", "安装锁", "Kunci pemasangan"),
    "assets": ("Local tools", "本地工具", "Alat setempat"),
    "writer": ("Project lock", "项目锁", "Kunci projek"),
    "inventory": ("Installed files", "已安装的文件", "Fail terpasang"),
    "enumerating": ("Listing installed files", "列出安装文件", "Menyenaraikan fail terpasang"),
    "hashing": ("Verifying file contents", "验证文件内容", "Mengesahkan kandungan fail"),
    "rechecking": ("Checking for file changes", "复查文件变动", "Menyemak perubahan fail"),
    "start_postgres": ("Starting PostgreSQL", "启动 PostgreSQL", "Memulakan PostgreSQL"),
    "start_neo4j": ("Starting Neo4j", "启动 Neo4j", "Memulakan Neo4j"),
    "children": ("Checking for remaining processes", "检查残留进程", "Menyemak baki proses"),
    "postgres": ("PostgreSQL",) * 3,
    "neo4j": ("Neo4j",) * 3,
    "project": ("Project access", "项目访问权限", "Akses projek"),
    "temporal": ("Temporal",) * 3,
    "embedding": ("Local embeddings", "本地嵌入", "Pembenaman setempat"),
    "graph": ("Graph service", "图谱服务", "Perkhidmatan graf"),
    "transfer": ("Transfer service", "传输服务", "Perkhidmatan pemindahan"),
    "launch_graph": ("Starting graph service", "启动图谱服务", "Memulakan perkhidmatan graf"),
    "launch_transfer": ("Starting transfer service", "启动传输服务", "Memulakan perkhidmatan pemindahan"),
    "launch_backend": ("Starting Workbench", "启动工作台", "Memulakan ruang kerja"),
    "brokers": ("Checking graph and transfer services", "检查图谱和传输服务", "Menyemak perkhidmatan graf dan pemindahan"),
    "backend": ("Waiting for Workbench", "等待工作台就绪", "Menunggu ruang kerja"),
    "health": ("Service health", "服务状态", "Status perkhidmatan"),
    "binding": ("Project identity", "项目身份", "Identiti projek"),
    "authorized_reads": ("Project data", "项目数据", "Data projek"),
    "allowance": ("Spending information", "费用信息", "Maklumat perbelanjaan"),
    "confine": ("Disabling Flash", "关闭 Flash", "Mematikan Flash"),
    "browser": ("Browser pairing", "浏览器配对", "Pemasangan pelayar"),
    "reconcile": ("Checking saved data", "检查已保存的数据", "Menyemak data tersimpan"),
    "listeners": ("Checking local ports", "检查本地端口", "Menyemak port setempat"),
    "checkpoint": ("Saving scheduler state", "保存调度器状态", "Menyimpan keadaan penjadual"),
    "stop_admissions": ("Stopping new requests", "停止接收新请求", "Menghentikan permintaan baharu"),
    "stop_browser": ("Closing browser connections", "关闭浏览器连接", "Menutup sambungan pelayar"),
    "stop_services": ("Stopping local services", "停止本地服务", "Menghentikan perkhidmatan setempat"),
    "stop_stores": ("Stopping databases", "停止数据库", "Menghentikan pangkalan data"),
}
for service in ("backend", "graph", "transfer", "embedding", "temporal", "postgres", "neo4j"):
    for prefix, labels in (("drain_", ("Finishing work", "完成任务", "Menyiapkan tugas")),
                           ("stop_", ("Stopping", "正在停止", "Menghentikan"))):
        STAGES[prefix + service] = tuple(f"{label} · {name}" for label, name in zip(labels, STAGES[service]))
TEXT.update({"stage_" + key: label for key, label in STAGES.items()})
TEXT["interrupted_phase"] = ("Last recorded shutdown step", "上次记录的关闭步骤", "Langkah penutupan terakhir direkodkan")
TEXT["retrying"] = ("Retrying", "重试中", "Mencuba semula")
TEXT["seconds"] = ("s", "秒", "s")
PHASES = {"install": "installing", "backup": "backing_up", "restore": "restoring",
          "verify": "verifying", "starting": "starting", "provision": "provision", "closing": "closing"}
VALUES = {"revision": r"[0-9a-f]{40}", "backup_pin": r"[0-9a-f]{64}", "pair": r"[0-9]{8}",
          "source_reader": r"[0-9a-f]{64}", "target_reader": r"[0-9a-f]{64}",
          "native_slot": r"[0-9a-f]{16}", "reader_digest": r"[0-9a-f]{64}", "backup_origin": r"[0-9a-f]{40}",
          "ready": r"http://127\.0\.0\.1:[1-9][0-9]{3,4}/research\?entry=open"}
CONSENT = ("owner", "current", "isolated")


def _settings(root):
    """Read only tool paths from a bounded, local settings file. Never read credentials."""
    try:
        path = clean(Path(root) / "settings.json")
        meta = path.stat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > 16384:
            return {}
        with path.open("rb") as stream:
            saved = json.loads(stream.read(16385))
        if isinstance(saved, dict):
            return {k: saved[k] for k in TOOLS if isinstance(saved.get(k), str) and _local(saved[k])}
    except (ValueError, OSError, RecursionError):
        pass
    return {}


def _local(value):
    path = Path(value)
    return (path.is_absolute() and path != path.parent and ".." not in path.parts and
            not value.startswith(("\\\\", "//")) and not re.search(r"[\x00-\x1f]", value))


def _paths(action, values):
    if action != "verify":
        yield "root"
    if action in BUILD or action == "check":
        yield from TOOLS
    if action == "open" and values["repair"]:
        yield from TOOLS[:3]
    if action == "open" and values["hosted"]:
        yield from FLASH
    if action in {"backup", "verify", "restore", "upgrade"}:
        yield "backup"


def _request(source, action, values):
    """Construct an operation from visible fields only. Never reuse hidden consent."""
    if action not in ACTIONS:
        raise ValueError("task", "failed")
    fields = dict.fromkeys(("root", *TOOLS, *FLASH, "backup", "fingerprint"), "")
    fields.update(source=str(source), hosted=action == "open" and values["hosted"],
                  offline=(action in BUILD or action == "check") and values["offline"],
                  restore_authorized=False)
    if fields["hosted"]:
        index = values.get("platforms", 0)
        if type(index) is not int or not 0 <= index <= 2:
            raise ValueError("platforms", "failed")
        fields["platforms"] = ("twitter,reddit", "twitter", "reddit")[index]
    for key in _paths(action, values):
        path = values[key].strip()
        if (path or key != "flash_policy") and not _local(path):
            raise ValueError(key, "missing")
        fields[key] = path
    if action in {"restore", "verify"}:
        pin = values["fingerprint"].strip().lower()
        if not re.fullmatch(VALUES["backup_pin"], pin):
            raise ValueError("fingerprint", "pin_error")
        fields["fingerprint"] = pin
    if action == "restore":
        for key in CONSENT:
            if values[key] is not True:
                raise ValueError(key, "confirm_error")
        fields["restore_authorized"] = True
    return fields


def _failure(exc):
    if isinstance(exc, FileExistsError):
        return "folder_exists"
    if isinstance(exc, FileNotFoundError):
        return "file_missing"
    if isinstance(exc, PermissionError):
        return "access_denied"
    if isinstance(exc, OSError) and exc.errno == 28:
        return "disk_space"
    code = str(exc)
    if code.startswith("cleanup_unconfirmed_"):
        return "shutdown_unconfirmed"
    return code if code in ERRORS else "operation_failed"


def _worker(action, fields, events, stop):
    def notify(code, value=""):
        if code == "progress":
            try:
                row = json.loads(value)
                key, state, elapsed = row["stage"], row["state"], row["elapsed_ms"]
                if key == "inventory" and state in ("enumerating", "hashing", "rechecking"):
                    key, state = state, "begin"
                if key in STAGES and state in ("begin", "retry", "failed") and type(elapsed) is int and elapsed >= 0:
                    events.put(("progress", ("stage_" + key, state, elapsed // 1000)))
            except (TypeError, ValueError, KeyError):
                pass
        elif code == "interrupted_phase" and isinstance(value, str) and value in STAGES:
            events.put((code, "stage_" + value))
        elif code == "ready" and action != "open":
            events.put(("activating", ""))
        elif code in PHASES or code in {"local_only", "reading_only", "recovery_only"}:
            events.put((PHASES.get(code, code), ""))
        elif code in VALUES and isinstance(value, str) and re.fullmatch(VALUES[code], value):
            events.put((code, value))

    try:
        from .actions import perform
        result = perform(action, fields, notify, stop)
        notify("revision", result.get("revision"))
        notify("backup_pin", result.get("fingerprint"))
    except Exception as exc:
        if isinstance(exc, ReaderMismatch):
            notify("source_reader", exc.source)
            notify("target_reader", exc.target)
        events.put(("failed", _failure(exc)))
    else:
        events.put(("done", "recovery_only" if result.get("recovery_only") is True else ""))


class _Desktop:
    def __init__(self, window, source):
        import tkinter as tk
        from tkinter import font, ttk

        self.window, self.source = window, source
        self.tk, self.ttk = tk, ttk
        self.lang, self.action = 0, "open"
        self.running = self.quit_after_stop = False
        self.stop = Event()
        self.events = SimpleQueue()
        window.title("NexaWeave · Windows x64")
        window.minsize(310, 240)
        window.geometry(f"{min(700, window.winfo_screenwidth()-30)}x{min(790, window.winfo_screenheight()-95)}")
        self.heading = font.nametofont("TkHeadingFont").copy()
        self.heading.configure(size=15, weight="bold")
        self.brand = font.nametofont("TkHeadingFont").copy()
        self.brand.configure(size=20, weight="bold")
        self.inputs = {k: tk.StringVar() for k in ("root", *TOOLS, *FLASH, "backup", "fingerprint")}
        for k in ("offline", "hosted", "repair", *CONSENT):
            self.inputs[k] = tk.BooleanVar()
        self.inputs["platforms"] = tk.IntVar(value=0)
        self.inputs["root"].set(str(Path(os.environ.get("LOCALAPPDATA", "")) / "NexaWeaveResearch"))
        self.last_root = None
        self._prefill()
        self.inputs["root"].trace_add("write", self._reset_consent)
        self.inputs["backup"].trace_add("write", self._reset_consent)
        self.inputs["fingerprint"].trace_add("write", self._reset_consent)

        frame = ttk.Frame(window)
        frame.pack(fill="both", expand=True)
        canvas = self.canvas = tk.Canvas(frame, highlightthickness=0, borderwidth=0, takefocus=False)
        scroll = ttk.Scrollbar(frame, command=canvas.yview)
        scroll.pack(side="right", fill="y")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        self.page = ttk.Frame(canvas, padding=(18, 15, 18, 24))
        self.wrapped = []
        embedded = canvas.create_window(0, 0, window=self.page, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(embedded, width=e.width))
        self.page.bind("<Configure>", self._size)
        window.bind("<MouseWheel>", self._wheel)
        window.bind("<FocusIn>", lambda e: window.after_idle(self._reveal, e.widget))
        window.protocol("WM_DELETE_WINDOW", self._close)
        self._form("task")

    def _reset_consent(self, *_):
        for k in CONSENT:
            self.inputs[k].set(False)

    def _prefill(self):
        root = self.inputs["root"].get().strip()
        if self.last_root == root:
            return
        self.last_root = root
        stored = _settings(root)
        stored.setdefault("tessdata", str(self.source / "backend/app/utils/ocr_tessdata"))
        for key in TOOLS:
            self.inputs[key].set(stored.get(key, ""))

    def _size(self, event):
        width = max(100, event.width - 40)
        for child in self.wrapped:
            child.configure(wraplength=width - (32 if isinstance(child, self.tk.Checkbutton) else 0))
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _layout(self):
        self.window.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _wheel(self, event):
        if not isinstance(event.widget, self.ttk.Combobox):
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _reveal(self, widget):
        if not widget.winfo_exists() or widget is self.window:
            return
        view = self.canvas
        y = widget.winfo_rooty() - view.winfo_rooty()
        bottom = y + widget.winfo_height()
        offset = y - 35 if y < 35 else max(0, bottom + 12 - view.winfo_height())
        if offset:
            view.yview_moveto((view.canvasy(0) + offset) / max(1, self.page.winfo_height()))

    def _t(self, key):
        return TEXT[key][self.lang]

    def _clear(self):
        for child in self.page.winfo_children():
            child.destroy()
        self.controls, self.wrapped = {}, []
        self.canvas.yview_moveto(0)
        self._label("NexaWeave", self.brand)
        self.ttk.Separator(self.page).pack(fill="x", pady=(6, 4))

    def _label(self, text, font="TkDefaultFont"):
        label = self.ttk.Label(self.page, text=text, font=font, justify="left", anchor="w",
                               wraplength=max(100, self.page.winfo_width()-40))
        label.pack(fill="x", pady=(6, 2))
        self.wrapped.append(label)
        return label

    def _button(self, key, command):
        button = self.ttk.Button(self.page, text=self._t(key), command=command, padding=(4, 8))
        button.pack(fill="x", pady=(14, 3))
        button.bind("<Return>", lambda _: (button.invoke(), "break")[1])
        return button

    def _choice(self, name, options, index, callback):
        self._label(self._t(name), "TkHeadingFont")
        choice = self.ttk.Combobox(self.page, state="readonly", values=options, width=1)
        choice.pack(fill="x", ipady=3)
        choice.current(index)
        choice.bind("<<ComboboxSelected>>", lambda _: callback(choice.current()))
        choice.bind("<MouseWheel>", lambda _: "break")
        self.controls[name] = choice

    def _language(self, index):
        self.lang = index
        self._form("language")

    def _task(self, index):
        self.action = ACTIONS[index]
        self._reset_consent()
        self.inputs["hosted"].set(False)
        self.inputs["repair"].set(False)
        self._form("task")

    def _toggle(self, key, redraw=False):
        toggle = self.tk.Checkbutton(self.page, text=self._t(key), anchor="w", justify="left",
                                     variable=self.inputs[key], takefocus=True, highlightthickness=2,
                                     wraplength=max(100, self.page.winfo_width()-72),
                                     command=(lambda: self._form(key)) if redraw else None)
        toggle.pack(fill="x", pady=(8, 0))
        self.wrapped.append(toggle)
        self.controls[key] = toggle

    def _path(self, key, title=None):
        caption = self._t(title or key)
        self._label(caption, "TkHeadingFont")
        row = self.ttk.Frame(self.page)
        row.pack(fill="x", pady=(2, 6))
        entry = self.ttk.Entry(row, textvariable=self.inputs[key], width=1)
        entry.pack(side="left", fill="x", expand=True, ipady=3)
        if key == "flash_file":
            # Only a file picker can supply the credential file. No key entry.
            entry.configure(state="readonly")
        if key == "root":
            entry.bind("<FocusOut>", lambda _: self._prefill())
        if key != "fingerprint":
            button = self.ttk.Button(row, text=self._t("browse"), width=-8,
                                     command=lambda: self._browse(key, caption, entry))
            button.pack(side="right", padx=(6, 0))
            button.bind("<Return>", lambda _: (button.invoke(), "break")[1])
        self.controls[key] = entry

    def _browse(self, key, caption, entry):
        from tkinter import filedialog
        from datetime import datetime

        if key in {"root", "backup", "tessdata"}:
            new = key == "backup" and self.action in {"backup", "upgrade"}
            path = filedialog.askdirectory(parent=self.window, title=caption, mustexist=True)
            if path and new:
                path = Path(path) / datetime.now().strftime("NexaWeave-%Y%m%d-%H%M%S")
            if path and key == "root" and self.action in {"install", "restore"}:
                path = Path(path) / "NexaWeaveResearch"
        else:
            path = filedialog.askopenfilename(parent=self.window, title=caption)
        if path:
            self.inputs[key].set(str(Path(path)))
            if key == "root":
                self._prefill()
            entry.xview_moveto(1)
        entry.focus_set()

    def _form(self, focus):
        self._clear()
        action = self.action
        self._choice("language", LANGUAGES, self.lang, self._language)
        self._choice("task", [self._t(a) for a in ACTIONS], ACTIONS.index(action), self._task)
        self._label(self._t(action + "_help"))
        if action != "verify":
            self._path("root", "destination" if action in {"install", "restore"} else "root")
        if action == "open":
            self._toggle("repair", redraw=True)
        tools = [k for k in _paths(action, {"repair": self.inputs["repair"].get(),
                                           "hosted": self.inputs["hosted"].get()}) if k in TOOLS]
        if tools:
            self._label(self._t("tools"), self.heading)
            for key in tools:
                self._path(key)
        if action in BUILD or action == "check":
            self._label(self._t("build_info"))
            self._toggle("offline")
        if action == "open":
            self._label(self._t("privacy"))
            self._toggle("hosted", redraw=True)
            if self.inputs["hosted"].get():
                self._choice("platforms", ("Twitter + Reddit", "Twitter", "Reddit"),
                             self.inputs["platforms"].get(), self.inputs["platforms"].set)
                for key in FLASH:
                    self._path(key)
        if action in {"backup", "upgrade"}:
            self._label(self._t("folder_help"))
            self._path("backup", "new_backup")
        if action in {"restore", "verify"}:
            self._path("backup", "backup_path")
            self._path("fingerprint")
        if action == "restore":
            for key in CONSENT:
                self._toggle(key)
        self._button(action, self._start)
        self._layout()
        self.controls[focus].focus_set()

    def _start(self):
        from tkinter import messagebox

        if self.running:
            return
        self._prefill()
        try:
            fields = _request(self.source, self.action, {k: v.get() for k, v in self.inputs.items()})
        except ValueError as exc:
            key, reason = exc.args
            messagebox.showerror(self._t(self.action), self._t(reason), parent=self.window)
            self.controls[key].focus_set()
            return
        if self.action in BUILD | {"rollback", "abandon", "resume", "reconcile"} or fields["hosted"]:
            detail = [self._t(self.action + "_help"), fields["root"], fields["backup"], self._t("confirm")]
            if fields["hosted"]:
                detail.insert(0, self._t("privacy"))
            if not messagebox.askyesno(self._t(self.action), "\n\n".join(filter(None, detail)),
                                       default="no", parent=self.window):
                return
        self._reset_consent()
        self.inputs["hosted"].set(False)
        self.inputs["flash_file"].set("")
        self.running = True
        self.stop.clear()
        self._clear()
        self._label(self._t(self.action), self.heading)
        self.status = self._label(self._t("working"), "TkHeadingFont")
        self.status.configure(takefocus=True)
        self.status.focus_set()
        self.last_phase = ""
        self.failed_phase = ""
        self.timer = None
        self.progress = self.ttk.Progressbar(self.page, mode="indeterminate")
        self.progress.pack(fill="x", pady=12)
        self.progress.start()
        self.details = {}
        self.stop_button = None
        if self.action == "open":
            self.stop_button = self._button("stop", self._stop)
            self.stop_button.focus_set()
        self._layout()
        Thread(target=_worker, args=(self.action, fields, self.events, self.stop)).start()
        self.window.after(80, self._poll)

    def _stop(self, quit_after=False):
        from tkinter import messagebox

        if self.stop.is_set() or not messagebox.askyesno("NexaWeave", self._t("cancel"),
                                                        parent=self.window, default="no"):
            return
        if not self.running:
            return
        self.quit_after_stop = quit_after
        self._closing()

    def _closing(self):
        self.stop.set()
        self.shutdown_offset = None
        self.timer = None
        self.status.configure(text=self._t("closing"))
        self.progress.start()
        self.stop_button.state(["disabled"])
        for key in ("pair", "ready", "local_only", "reading_only", "recovery_only"):
            for widget in self.details.pop(key, ()):
                if widget in self.wrapped:
                    self.wrapped.remove(widget)
                widget.destroy()

    def _close(self):
        if not self.running:
            self.window.destroy()
        elif self.action == "open":
            self._stop(quit_after=True)
        else:
            self.window.bell()
            self.status.focus_set()

    def _detail(self, key, value):
        if key in self.details:
            if key == "pair":
                pin = self.details[key][-1]
                pin.configure(state="normal")
                pin.delete(0, "end")
                pin.insert(0, value)
                pin.configure(state="readonly")
            return
        caption = self._t("address" if key == "ready" else key)
        widgets = [self._label(caption)]
        if value:
            font = self.heading if key == "pair" else "TkFixedFont"
            field = self.ttk.Entry(self.page, font=font, width=1, exportselection=False)
            field.insert(0, value)
            field.configure(state="readonly")
            field.pack(fill="x", ipady=4, pady=3)
            widgets.append(field)
            if key in {"pair", "backup_pin"}:
                field.focus_set()
        self.details[key] = widgets

    def _poll(self):
        while True:
            try:
                code, value = self.events.get_nowait()
            except Empty:
                if self.timer:
                    label, started, previous = self.timer
                    elapsed = int(time.monotonic() - started)
                    if elapsed > previous:
                        hint = ""
                        if time.monotonic() - getattr(self, "phase_started", started) >= 30:
                            hint = "\n" + self._t("wait_one")
                        self.status.configure(text=f"{label} · {elapsed} {self._t('seconds')}{hint}")
                        self.timer = label, started, elapsed
                self.window.after(80, self._poll)
                return
            if code in {"failed", "done"}:
                self._finish(code, value)
                return
            if code == "progress":
                stage, state, elapsed = value
                cleanup = (stage.startswith(("stage_stop_", "stage_drain_"))
                           or stage in {"stage_checkpoint", "stage_listeners", "stage_reconcile", "stage_children"})
                if "ready" in self.details:
                    if stage == "stage_binding":
                        # Re-pairing checks must not displace the live status.
                        continue
                    if cleanup:
                        # A failed launch or health check can start teardown
                        # without the user selecting Stop or a closing event.
                        self._closing()
                if self.stop.is_set():
                    if not cleanup:
                        continue
                    # The trace starts at launch, possibly hours before Stop.
                    if self.shutdown_offset is None:
                        self.shutdown_offset = elapsed
                    elapsed = max(0, elapsed - self.shutdown_offset)
                if state == "failed":
                    self.failed_phase = self.failed_phase or stage
                    continue
                self.last_phase = stage
                prefix = self._t("retrying") + " · " if state == "retry" else ""
                self.phase_started = time.monotonic()
                self.timer = prefix + self._t(stage), self.phase_started - elapsed, elapsed
                self.status.configure(text=f"{prefix}{self._t(stage)} · {elapsed} {self._t('seconds')}")
                self._layout()
                continue
            if self.stop.is_set():
                continue
            if code == "interrupted_phase":
                self._detail(code, self._t(value))
            elif code == "closing":
                self.last_phase = code
                self._closing()
            elif code in VALUES or code in {"local_only", "reading_only", "recovery_only"}:
                if code == "ready":
                    self.timer = None
                    self.progress.stop()
                    self.status.configure(text=self._t("ready"))
                self._detail(code, value)
            else:
                self.timer = None
                self.last_phase = code
                self.status.configure(text=self._t(code))
            self._layout()

    def _finish(self, code, value):
        self.running = False
        if self.stop_button:
            self._closing()
            self.stop_button.destroy()
        self.progress.stop()
        self.progress.destroy()
        if code == "failed":
            self.status.configure(text=f"{self._t('failed')} · {value}")
            phase = self.failed_phase or self.last_phase
            if phase:
                self._label(f"{self._t('previous')} · {self._t(phase)}")
            self._label(REPAIRS[ERRORS[value]][0][self.lang])
        elif self.quit_after_stop:
            self.window.destroy()
            return
        else:
            self.status.configure(text=self._t("closed" if self.action == "open" else "done"))
            if value == "recovery_only":
                self._label(self._t(value))
            self.action = {"check": "install", "backup": "verify"}.get(self.action, "open")
        self.quit_after_stop = False
        self._button("return", lambda: self._form("task"))
        self._layout()
        self.status.focus_set()


def run(source: Path):
    import tkinter as tk

    window = tk.Tk()
    _Desktop(window, source)
    window.mainloop()
