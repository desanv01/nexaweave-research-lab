const en = {
  synthetic: 'Synthetic workload', support: 'Supported claims',
  previous: 'Previous attempts', next: 'Next attempts',
  hits: 'Complete evidence in the first ten / answerable questions', report: 'Report revision', decisive: 'Decisive evidence', opposing: 'Opposing evidence',
  title: 'Quality and cost', close: 'Close', reload: 'Reload result', loading: 'Checking the saved result…',
  ready: 'Saved result loaded', empty: 'No result has been saved for this project.',
  failed: 'The result or your access could not be verified. Reload to try again.',
  saving: 'Verifying the file and your access…', saved: 'Verified download started', save: 'Save',
  summary: 'Completed attempts', longest: 'Longest recorded attempt', estimated: 'Estimated cost', held: 'Still held',
  note: 'An estimate and a hold can cover the same call. Do not add them together.',
  private: 'Answers and quotations are withheld here. Open the original report to check supporting and opposing evidence.',
  check: 'Review incomplete attempts and regressions in Advanced before relying on this result.',
  uncertain: 'Check the receipt before retrying. A charge may still be pending.',
  measures: 'Measured outcomes', metric: 'Measure', baseline: 'Baseline', candidate: 'Candidate', comparison: 'Comparison',
  inputs: 'Compared inputs', workload: 'Workload', hardware: 'Hardware', profile: 'Profile', model: 'Model',
  local: 'Local', hosted: 'Hosted', digest: 'Result SHA-256',
  attempts: 'Recorded attempts', attempt: 'Attempt', duration: 'Elapsed time', receipt: 'Receipt SHA-256',
  ranks: 'Required evidence positions', missing: 'Missing', lexical: 'Lexical', embedding: 'Embedding', graph: 'Graph', hybrid: 'Hybrid',
  statuses: {
    improved: 'Improved', regressed: 'Regressed', equivalent: 'Equivalent', insufficient: 'Insufficient data',
    unavailable: 'Unavailable', incomplete: 'Incomplete', unsupported: 'Unsupported', completed: 'Completed',
    refused: 'Refused', failed: 'Failed', cancelled: 'Cancelled', timeout: 'Timed out', uncertain: 'Uncertain', skipped: 'Skipped'
  },
  operations: { search: 'Search', import: 'Import', graph: 'Graph', report: 'Report', followup: 'Follow-up', save: 'Save', recovery: 'Recovery', question: 'Question', replay: 'Replay', native: 'Native run' },
  metrics: {
    support_pct: 'Supported claims (%)', contradictions: 'Contradictions', unsupported_claims: 'Unsupported claims',
    abstentions: 'Abstentions', recall_pct: 'Recall (%)', mrr: 'Mean reciprocal rank', precision_pct: 'Precision (%)',
    usable_ms: 'Time to usable result (ms)', completion_ms: 'Completion (ms)', delivery_ms: 'Delivery (ms)',
    peak_mib: 'Peak memory (MiB)', disk_mib: 'Disk (MiB)', graph_lag_ms: 'Graph lag (ms)', connections: 'Connections',
    calls: 'Calls', input_tokens: 'Input tokens', output_tokens: 'Output tokens', estimated_usd: 'Estimated (USD)',
    held_usd: 'Held (USD)', confirmed_usd: 'Confirmed (USD)'
  }
}

const zh = {
  synthetic: '合成工作负载', support: '有证据支持的主张',
  previous: '上一组尝试', next: '下一组尝试',
  hits: '前十条结果中证据齐全 / 可回答问题', report: '报告版本', decisive: '关键证据', opposing: '反面证据',
  title: '质量与成本', close: '关闭', reload: '重新加载结果', loading: '正在核验已保存的结果…',
  ready: '已加载保存的结果', empty: '此项目尚未保存结果。', failed: '无法核验结果或访问权限。请重新加载。',
  saving: '正在核验文件和访问权限…', saved: '文件已核验，开始下载', save: '保存',
  summary: '已完成的尝试', longest: '记录中耗时最长的尝试', estimated: '预估费用', held: '仍在冻结的金额',
  note: '预估费用与冻结金额可能涉及同一次调用，请勿相加。',
  private: '此处不显示回答和引文。请打开原报告，核查支持及反对证据。',
  check: '请先在高级模式中查看未完成的尝试和退步项，再使用此结果。',
  uncertain: '重试前请先核对回执，费用可能仍待结算。',
  measures: '实测结果', metric: '指标', baseline: '基准版本', candidate: '候选版本', comparison: '比较',
  inputs: '比较条件', workload: '工作负载', hardware: '硬件', profile: '运行环境', model: '模型',
  local: '本地', hosted: '托管', digest: '结果 SHA-256',
  attempts: '尝试记录', attempt: '尝试', duration: '耗时', receipt: '回执 SHA-256',
  ranks: '必需证据的排名', missing: '未找到', lexical: '词法', embedding: '嵌入', graph: '图谱', hybrid: '混合',
  statuses: {
    improved: '改善', regressed: '退步', equivalent: '相当', insufficient: '数据不足', unavailable: '不可用',
    incomplete: '未完成', unsupported: '不支持', completed: '已完成', refused: '已拒绝', failed: '失败',
    cancelled: '已取消', timeout: '超时', uncertain: '不确定', skipped: '已跳过'
  },
  operations: { search: '搜索', import: '导入', graph: '图谱', report: '报告', followup: '追问', save: '保存', recovery: '恢复', question: '提问', replay: '回放', native: '原生运行' },
  metrics: {
    support_pct: '有证据支持的主张 (%)', contradictions: '矛盾数', unsupported_claims: '无证据支持的主张',
    abstentions: '弃答数', recall_pct: '召回率 (%)', mrr: '平均倒数排名', precision_pct: '精确率 (%)',
    usable_ms: '首次可用结果耗时 (ms)', completion_ms: '完成耗时 (ms)', delivery_ms: '交付耗时 (ms)',
    peak_mib: '峰值内存 (MiB)', disk_mib: '磁盘 (MiB)', graph_lag_ms: '图谱延迟 (ms)', connections: '连接数',
    calls: '调用次数', input_tokens: '输入词元', output_tokens: '输出词元', estimated_usd: '预估费用 (USD)',
    held_usd: '冻结金额 (USD)', confirmed_usd: '已确认费用 (USD)'
  }
}

const ms = {
  synthetic: 'Beban kerja sintetik', support: 'Dakwaan disokong',
  previous: 'Percubaan sebelumnya', next: 'Percubaan seterusnya',
  hits: 'Bukti lengkap dalam sepuluh hasil pertama / soalan yang boleh dijawab', report: 'Versi laporan', decisive: 'Bukti utama', opposing: 'Bukti bertentangan',
  title: 'Kualiti dan kos', close: 'Tutup', reload: 'Muat semula hasil', loading: 'Menyemak hasil tersimpan…',
  ready: 'Hasil tersimpan dimuatkan', empty: 'Belum ada hasil yang disimpan untuk projek ini.',
  failed: 'Hasil atau akses anda tidak dapat disahkan. Muat semula untuk mencuba lagi.',
  saving: 'Mengesahkan fail dan akses anda…', saved: 'Fail disahkan dan muat turun bermula', save: 'Simpan',
  summary: 'Percubaan selesai', longest: 'Percubaan paling lama yang direkodkan', estimated: 'Anggaran kos', held: 'Amaun masih ditahan',
  note: 'Anggaran dan amaun yang ditahan mungkin meliputi panggilan yang sama. Jangan jumlahkan kedua-duanya.',
  private: 'Jawapan dan petikan disembunyikan di sini. Buka laporan asal untuk menyemak bukti yang menyokong dan menyangkal.',
  check: 'Semak percubaan yang belum selesai dan kemerosotan dalam mod Lanjutan sebelum menggunakan hasil ini.',
  uncertain: 'Semak resit sebelum mencuba lagi. Caj mungkin belum dimuktamadkan.',
  measures: 'Hasil pengukuran', metric: 'Ukuran', baseline: 'Asas', candidate: 'Calon', comparison: 'Perbandingan',
  inputs: 'Input yang dibandingkan', workload: 'Beban kerja', hardware: 'Perkakasan', profile: 'Profil', model: 'Model',
  local: 'Setempat', hosted: 'Dihoskan', digest: 'SHA-256 hasil',
  attempts: 'Percubaan yang direkodkan', attempt: 'Percubaan', duration: 'Tempoh', receipt: 'SHA-256 resit',
  ranks: 'Kedudukan bukti yang diperlukan', missing: 'Tiada', lexical: 'Leksikal', embedding: 'Pembenaman', graph: 'Graf', hybrid: 'Hibrid',
  statuses: {
    improved: 'Bertambah baik', regressed: 'Merosot', equivalent: 'Setara', insufficient: 'Data tidak mencukupi',
    unavailable: 'Tidak tersedia', incomplete: 'Tidak lengkap', unsupported: 'Tidak disokong', completed: 'Selesai',
    refused: 'Ditolak', failed: 'Gagal', cancelled: 'Dibatalkan', timeout: 'Tamat masa', uncertain: 'Tidak pasti', skipped: 'Dilangkau'
  },
  operations: { search: 'Carian', import: 'Import', graph: 'Graf', report: 'Laporan', followup: 'Susulan', save: 'Simpan', recovery: 'Pemulihan', question: 'Soalan', replay: 'Main semula', native: 'Pelaksanaan natif' },
  metrics: {
    support_pct: 'Dakwaan disokong (%)', contradictions: 'Percanggahan', unsupported_claims: 'Dakwaan tanpa sokongan',
    abstentions: 'Soalan tidak dijawab', recall_pct: 'Dapatan semula (%)', mrr: 'Min kedudukan salingan', precision_pct: 'Ketepatan (%)',
    usable_ms: 'Masa sehingga hasil boleh digunakan (ms)', completion_ms: 'Penyelesaian (ms)', delivery_ms: 'Penghantaran (ms)',
    peak_mib: 'Memori puncak (MiB)', disk_mib: 'Cakera (MiB)', graph_lag_ms: 'Kelewatan graf (ms)', connections: 'Sambungan',
    calls: 'Panggilan', input_tokens: 'Token input', output_tokens: 'Token output', estimated_usd: 'Anggaran (USD)',
    held_usd: 'Ditahan (USD)', confirmed_usd: 'Disahkan (USD)'
  }
}

export const qualityCopy = locale => ({ zh, ms })[locale] || en
