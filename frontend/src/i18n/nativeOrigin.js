const messages = {
  guide: [
    'Seed posts set up the simulation. Transfers and feed views alone do not show a reaction. Check the actor, target and outcome before calling a response voluntary.',
    '初始帖用于设置模拟。仅凭跨平台传递或查看动态，无法认定角色作出了反应。判断是否主动回应前，请核对角色、对象和操作结果。',
    'Siaran awal menyediakan simulasi. Pemindahan dan paparan suapan sahaja tidak membuktikan reaksi. Semak pelaku, sasaran dan hasil sebelum menyifatkan respons sebagai sukarela.',
  ],
  seed: ['Seed post · simulation setup', '初始帖 · 模拟设置', 'Siaran awal · persediaan simulasi'],
  offset: ['Record offset', '记录偏移量', 'Ofset rekod'],
  created: ['Created post ID', '新帖 ID', 'ID siaran baharu'],
  reposted: ['Reposted post ID', '被转发的帖子 ID', 'ID siaran yang dikongsi semula'],
  initial_follow: ['Initial follow · simulation setup', '初始关注 · 模拟设置', 'Ikutan awal · persediaan simulasi'],
  transfer: ['Cross-platform transfer', '跨平台传递', 'Pemindahan antara platform'],
  exposure: ['Feed or search activity', '动态或搜索活动', 'Aktiviti suapan atau carian'],
  abstained: ['Actor abstained', '角色未采取行动', 'Pelaku tidak bertindak'],
  explicit: ['Recorded actor action · intent unverified', '已记录角色操作 · 意图未核实', 'Tindakan pelaku direkodkan · niat belum disahkan'],
  later: ['Later activity · intent unverified', '后续活动 · 意图未核实', 'Aktiviti susulan · niat belum disahkan'],
  unsuccessful: ['No confirmed action', '操作未获确认', 'Tindakan belum disahkan'],
  unknown: ['Origin unclear', '来源不明', 'Asal tidak jelas'],
}
const locales = Object.fromEntries(['en', 'zh', 'ms'].map((key, i) =>
  [key, Object.fromEntries(Object.entries(messages).map(([name, values]) => [name, values[i]]))]))
export const nativeOriginCopy = locale => locales[locale] || locales.en
