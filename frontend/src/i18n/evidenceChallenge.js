const en = {
  enable: 'Challenge the evidence', read: 'Read report and choose citations', heading: 'Report citations', revision: 'Project revision',
  run: 'Simulation run', context: 'This is a saved revision. Newer evidence may exist.',
  guide: 'Choose one to six citations. The check uses source passages and recorded events. If support is insufficient, the answer will say so.',
  full: 'Full saved report', selected: 'Citations selected', native: 'Simulated event', source: 'Source passage',
  hint: 'The question includes [Evidence] and the selected citations. The total limit is 4,000 characters. Leave citation markers out of your text.',
  original: 'Open the original report for another question', technical: 'Technical details', recent: 'Latest turn on this page',
  evidence: 'Inspect evidence', challenge: 'Evidence requested', warning: 'Check the tool trace and supporting records. A simulated event is not an interview.',
}
const zh = {
  enable: '质询证据', read: '读取报告并选择引用', heading: '报告引用', revision: '项目版本', run: '模拟运行',
  context: '这是已保存的版本，可能有更新的证据。', guide: '选择一至六条引用。系统将核查来源段落和已记录的事件。证据不足时，回答会明确说明。',
  full: '已保存的完整报告', selected: '已选引用', native: '模拟事件', source: '来源段落',
  hint: '问题会包含 [Evidence] 和所选引用，总长度不得超过 4,000 个字符。请勿在问题中手动加入引用标记。',
  original: '打开原始报告以继续提问', technical: '技术详情', recent: '本页最新回合', evidence: '检查证据', challenge: '已请求核查证据',
  warning: '请核对工具轨迹和支持记录。模拟事件并非真实访谈。',
}
const ms = {
  enable: 'Cabar bukti', read: 'Baca laporan dan pilih rujukan', heading: 'Rujukan laporan', revision: 'Semakan projek', run: 'Larian simulasi',
  context: 'Ini versi yang disimpan. Bukti yang lebih baharu mungkin tersedia.',
  guide: 'Pilih satu hingga enam rujukan. Semakan menggunakan petikan sumber dan peristiwa yang direkodkan. Jawapan akan menyatakan jika bukti tidak mencukupi.',
  full: 'Laporan penuh yang disimpan', selected: 'Rujukan dipilih', native: 'Peristiwa simulasi', source: 'Petikan sumber',
  hint: 'Soalan merangkumi [Evidence] dan rujukan yang dipilih. Had keseluruhan ialah 4,000 aksara. Jangan masukkan penanda rujukan sendiri.',
  original: 'Buka laporan asal untuk soalan seterusnya', technical: 'Butiran teknikal', recent: 'Giliran terkini pada halaman ini',
  evidence: 'Periksa bukti', challenge: 'Bukti diminta', warning: 'Semak jejak alat dan rekod sokongan. Peristiwa simulasi bukan temu bual.',
}
export const challengeCopy = locale => locale === 'zh' ? zh : locale === 'ms' ? ms : en
