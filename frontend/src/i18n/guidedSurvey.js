const messages = {
  en: {
    protectedActors: 'Ask protected actors',
    unavailable: 'Unable to confirm the selected actors and active platforms. Check the simulation before sending.',
    download: 'Download survey results (JSON)',
    exportTooLarge: 'These survey results exceed the JSON download limit.',
    exportFailed: 'The survey results download could not start.',
    missing: 'No reply available',
    unknownPlatform: 'Platform unavailable',
    actor: id => `Agent ${id}`
  },
  zh: {
    protectedActors: '向受保护的角色提问',
    unavailable: '无法确认所选角色和可用平台。请先检查模拟状态。',
    download: '下载问卷结果（JSON）',
    exportTooLarge: '这些问卷结果超出了 JSON 下载大小限制。',
    exportFailed: '无法开始下载问卷结果。',
    missing: '未收到可显示的回复',
    unknownPlatform: '平台不明',
    actor: id => `智能体 ${id}`
  },
  ms: {
    protectedActors: 'Tanya pelaku dilindungi',
    unavailable: 'Pelaku dan platform aktif tidak dapat disahkan. Semak simulasi sebelum menghantar.',
    download: 'Muat turun hasil tinjauan (JSON)',
    exportTooLarge: 'Hasil tinjauan ini melebihi had muat turun JSON.',
    exportFailed: 'Muat turun hasil tinjauan tidak dapat dimulakan.',
    missing: 'Tiada jawapan tersedia',
    unknownPlatform: 'Platform tidak diketahui',
    actor: id => `Ejen ${id}`
  }
}

export const guidedSurveyCopyFor = locale => Object.hasOwn(messages, locale) ? messages[locale] : messages.en
