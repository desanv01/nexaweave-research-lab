const messages = {
  en: {
    check: 'Preview pages without saving', retry: 'Read this page again', duplicate_layer: 'Duplicate text layer', conflicting_layer: 'Readings differ', unreadable: 'Unreadable', unsupportedPage: 'Unsupported page',
    verifyScan: 'Check this OCR reading against the original page, especially names, quantities and negatives.',
    conflict: 'Nothing saved. Compare both readings and supply a corrected PDF before using this evidence.',
    store: 'Save file and extracted evidence', saved: 'Original verified against the upload.',
    language: 'Local OCR language for scanned pages', automatic: 'English (default)',
    review: 'Review extraction', text: 'Native text', blank: 'Blank', mixed: 'Text and image', image_only: 'Scanned image',
    ordinary: 'Original order', ordered: 'Layout order', cells: 'Table / row / cell', ranges: 'OCR character ranges',
    unknown: 'If the reply was lost, check this revision before trying again.',
    refused: 'No evidence saved. Check the format, OCR language pack and page limits, then prepare a corrected file.',
    search: 'Search retained passages', query: 'Words to find', run: 'Find evidence', empty: 'No matching passage in this scope.',
    scope: 'Search scope', whole: 'Entire revision', chosen: 'Selected passages only', partial: 'Incomplete source coverage',
    results: 'Ranked by word match. No model call.', open: 'Read passage', count: 'Passages searched', missing: 'Excluded', unavailable: 'Search unavailable. Check this revision and access again.',
    batch: 'All passages in order', window: 'Reviewed passages', settle: 'Verified graph receipts', cost: 'Maximum total (USD)', resume: 'Check saved operations', pending: 'Stopped before the next passage. Verify this operation before continuing.'
  },
  zh: {
    check: '预览页面，不保存', retry: '重新识别本页', duplicate_layer: '重复文本层', conflicting_layer: '识别结果不一致', unreadable: '无法读取', unsupportedPage: '不支持此页',
    verifyScan: '请对照原页核实识别结果，尤其注意名称、数量和否定词。',
    conflict: '未保存。请对照识别结果，提供修正后的 PDF 再使用证据。',
    store: '保存文件和提取的证据', saved: '原件与上传文件一致。', language: '扫描页的本地 OCR 语言', automatic: '英语（默认）',
    review: '检查提取结果', text: '原生文本', blank: '空白', mixed: '图文混合', image_only: '扫描图像', ordinary: '原始顺序', ordered: '版面顺序',
    cells: '表格 / 行 / 单元格', ranges: 'OCR 字符范围', unknown: '如果响应丢失，请先核对此修订版，再尝试操作。',
    refused: '未保存证据。请检查格式、OCR 语言包和页面限制，再准备更正后的文件。',
    search: '搜索已保留片段', query: '搜索词', run: '查找证据', empty: '此范围内没有匹配的片段。', scope: '搜索范围',
    whole: '整个修订版', chosen: '仅所选片段', partial: '来源覆盖不完整', results: '按词语匹配排序。未调用模型。', open: '阅读片段',
    count: '已搜索片段', missing: '已排除', unavailable: '无法搜索。请重新检查修订版和访问权限。',
    batch: '按顺序处理全部片段', window: '已审阅片段', settle: '已验证的图谱回执', cost: '费用上限（美元）', resume: '检查已保存的操作', pending: '已在下一片段前停止。请核实操作再继续。'
  },
  ms: {
    check: 'Pratonton halaman tanpa menyimpan', retry: 'Baca semula halaman ini', duplicate_layer: 'Lapisan teks berganda', conflicting_layer: 'Bacaan berbeza', unreadable: 'Tidak dapat dibaca', unsupportedPage: 'Halaman tidak disokong',
    verifyScan: 'Semak bacaan OCR dengan halaman asal, terutama nama, kuantiti dan kata nafi.',
    conflict: 'Tiada data disimpan. Bandingkan kedua-dua bacaan dan berikan PDF yang dibetulkan sebelum menggunakan bukti.',
    store: 'Simpan fail dan bukti yang diekstrak', saved: 'Fail asal sepadan dengan muat naik.', language: 'Bahasa OCR setempat untuk halaman imbasan', automatic: 'Inggeris (lalai)',
    review: 'Semak pengekstrakan', text: 'Teks asal', blank: 'Kosong', mixed: 'Teks dan imej', image_only: 'Imej imbasan', ordinary: 'Susunan asal', ordered: 'Susunan reka letak',
    cells: 'Jadual / baris / sel', ranges: 'Julat aksara OCR', unknown: 'Jika jawapan terputus, semak versi ini sebelum mencuba lagi.',
    refused: 'Tiada bukti disimpan. Semak format, pek bahasa OCR dan had halaman sebelum menyediakan fail yang dibetulkan.',
    search: 'Cari petikan tersimpan', query: 'Perkataan carian', run: 'Cari bukti', empty: 'Tiada petikan sepadan dalam skop ini.', scope: 'Skop carian',
    whole: 'Seluruh versi', chosen: 'Petikan terpilih sahaja', partial: 'Liputan sumber tidak lengkap', results: 'Mengikut padanan perkataan. Tiada panggilan model.',
    open: 'Baca petikan', count: 'Petikan dicari', missing: 'Dikecualikan', unavailable: 'Carian tidak tersedia. Semak versi dan akses semula.',
    batch: 'Semua petikan mengikut urutan', window: 'Petikan disemak', settle: 'Resit graf disahkan', cost: 'Jumlah maksimum (USD)', resume: 'Semak operasi tersimpan', pending: 'Berhenti sebelum petikan seterusnya. Sahkan operasi ini dahulu.'
  }
}
export const documentCopy = locale => messages[locale] || messages.en
