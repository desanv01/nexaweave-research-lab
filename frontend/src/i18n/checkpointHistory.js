const messages = {
  en: {
    historical: 'Historical revision · incompatible with this project or runtime',
    title: 'Saved checkpoints', lead: 'Find a capture or return to its continuation. Opening a record never starts a run.',
    refresh: 'Find checkpoints', none: 'No matching captures on this page.', previous: 'Previous', next: 'Next',
    actors: 'actors', rounds: 'rounds', updated: 'Updated', capture: 'Open capture', open: 'Opened saved state',
    existing: 'Opened the linked continuation. Check its status before taking another action.',
    again: 'Use the saved record to return to the existing child.', after: 'Saved after round', reddit: 'Saved after the original Reddit post',
    cut: 'Capture at the next safe boundary', waiting: 'Stop requested. Refresh for the confirmed boundary.',
    review: 'Check capture compatibility', eligible: 'Capture is available at this boundary',
    frozen: 'Uses the original prepared sources. Later changes are not added to actor memory.',
    planned: 'Planned stop after round', queued: 'Pending transfers at capture', inherited: 'Inherited records',
    reasons: { actors: 'Check the actor count for this profile.', clock: 'Check the number of rounds and the simulation clock.',
      model: 'Select a compatible, authorized model for this profile.', seed: 'This initial transfer mode cannot be checkpointed.',
      preparation: 'Select a native READY preparation.', configuration: 'Review actor schedules, initial posts, the clock and execution controls.' }
  },
  zh: {
    historical: '历史版本 · 与当前项目或运行环境不兼容',
    title: '已保存的检查点', lead: '查找检查点或打开续跑记录。打开记录不会启动模拟。',
    refresh: '查找检查点', none: '此页没有匹配的检查点。', previous: '上一页', next: '下一页',
    actors: '名角色', rounds: '轮', updated: '更新于', capture: '打开检查点', open: '已打开保存的状态',
    existing: '已打开关联续跑记录。继续操作前请检查状态。', again: '从检查点打开已有的续跑记录。',
    after: '检查点轮次', reddit: '保存于 Reddit 初始帖子发布后', cut: '在下一个安全边界保存',
    waiting: '已请求停止。请刷新以确认保存位置。', review: '检查保存条件', eligible: '可在此边界保存',
    frozen: '使用原始准备资料。后续变更不会加入角色记忆。', planned: '计划停止轮次', queued: '保存时待传递', inherited: '继承记录',
    reasons: { actors: '请检查角色数量。', clock: '请检查轮次与模拟时钟。', model: '请选择兼容且已授权的模型。',
      seed: '此初始传递模式不支持检查点。', preparation: '请选择已就绪的原生配置。', configuration: '请检查角色计划、初始帖子、时钟与运行控制。' }
  },
  ms: {
    historical: 'Semakan lama · tidak serasi dengan projek atau persekitaran ini',
    title: 'Titik semak tersimpan', lead: 'Cari rakaman atau sambungannya. Membuka rekod tidak memulakan simulasi.',
    refresh: 'Cari titik semak', none: 'Tiada rekod sepadan pada halaman ini.', previous: 'Sebelumnya', next: 'Seterusnya',
    actors: 'pelaku', rounds: 'pusingan', updated: 'Dikemas kini', capture: 'Buka titik semak', open: 'Keadaan tersimpan dibuka',
    existing: 'Sambungan sedia ada dibuka. Semak status sebelum tindakan seterusnya.', again: 'Buka sambungan sedia ada melalui rekod tersimpan.',
    after: 'Disimpan selepas pusingan', reddit: 'Disimpan selepas hantaran asal Reddit', cut: 'Simpan pada sempadan selamat seterusnya',
    waiting: 'Permintaan berhenti dihantar. Muat semula untuk mengesahkan sempadan.', review: 'Semak keserasian', eligible: 'Boleh disimpan pada sempadan ini',
    frozen: 'Menggunakan sumber persediaan asal. Perubahan kemudian tidak ditambah ke ingatan pelaku.',
    planned: 'Berhenti selepas pusingan', queued: 'Pemindahan tertunda semasa simpanan', inherited: 'Rekod diwarisi',
    reasons: { actors: 'Semak bilangan pelaku profil ini.', clock: 'Semak bilangan pusingan dan jam simulasi.',
      model: 'Pilih model serasi yang dibenarkan.', seed: 'Mod pemindahan awal ini tidak menyokong titik semak.',
      preparation: 'Pilih persediaan asli yang sedia.', configuration: 'Semak jadual pelaku, hantaran awal, jam dan kawalan.' }
  }
}
export const checkpointHistoryCopy = locale => messages[locale] || messages.en
