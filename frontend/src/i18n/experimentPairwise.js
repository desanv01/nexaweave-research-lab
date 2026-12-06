const experimentPairwiseCopy = {
  en: {
    title: 'Pairwise observation report',
    hint: 'Each difference is the right recorded count minus the left recorded count. The differences describe retained observations only.',
    choose: 'Choose a left and right pair',
    left: 'Left',
    right: 'Right',
    delta: 'Right minus left',
    noSharedPlatform: 'No platform is shared by these members.',
    loadCitations: 'Load recording citations',
    downloadCitedJson: 'Download cited JSON',
    conclusion: 'Cited comparison',
    directions: { mixed_direction: 'Changes in both directions', increase: 'Increase', decrease: 'Decrease',
      unchanged: 'Unchanged', unavailable: 'Comparison unavailable' }
  },
  zh: {
    title: '成对观察报告',
    hint: '每项差值等于右侧记录计数减去左侧记录计数。差值仅描述保留的观察结果。',
    choose: '选择一对左右成员',
    left: '左侧',
    right: '右侧',
    delta: '右侧减左侧',
    noSharedPlatform: '这两个成员没有共同平台。',
    loadCitations: '加载运行记录引证',
    downloadCitedJson: '下载带引证的 JSON',
    conclusion: '带引证的比较',
    directions: { mixed_direction: '有增有减', increase: '增加', decrease: '减少',
      unchanged: '无变化', unavailable: '无法比较' }
  },
  ms: {
    title: 'Laporan pemerhatian berpasangan',
    hint: 'Setiap perbezaan dikira dengan menolak kiraan tercatat di kiri daripada kiraan di kanan. Perbezaan ini hanya menggambarkan pemerhatian yang disimpan.',
    choose: 'Pilih pasangan kiri dan kanan',
    left: 'Kiri',
    right: 'Kanan',
    delta: 'Kanan tolak kiri',
    noSharedPlatform: 'Kedua-dua ahli ini tiada platform bersama.',
    loadCitations: 'Muatkan rujukan rakaman',
    downloadCitedJson: 'Muat turun JSON dengan rujukan',
    conclusion: 'Perbandingan dengan rujukan',
    directions: { mixed_direction: 'Perubahan dalam kedua-dua arah', increase: 'Peningkatan', decrease: 'Penurunan',
      unchanged: 'Tiada perubahan', unavailable: 'Perbandingan tidak tersedia' }
  }
}

export function experimentPairwiseCopyFor(locale) {
  return Object.hasOwn(experimentPairwiseCopy, locale) ? experimentPairwiseCopy[locale] : experimentPairwiseCopy.en
}
