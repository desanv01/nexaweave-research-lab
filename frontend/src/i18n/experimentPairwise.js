const experimentPairwiseCopy = {
  en: {
    title: 'Pairwise observation report',
    hint: 'Each difference is the right recorded count minus the left recorded count. The differences describe retained observations only.',
    choose: 'Choose a left and right pair',
    left: 'Left',
    right: 'Right',
    delta: 'Right minus left',
    noSharedPlatform: 'No platform is shared by these members.'
  },
  zh: {
    title: '成对观察报告',
    hint: '每项差值等于右侧记录计数减去左侧记录计数。差值仅描述保留的观察结果。',
    choose: '选择一对左右成员',
    left: '左侧',
    right: '右侧',
    delta: '右侧减左侧',
    noSharedPlatform: '这两个成员没有共同平台。'
  },
  ms: {
    title: 'Laporan pemerhatian berpasangan',
    hint: 'Setiap perbezaan dikira dengan menolak kiraan tercatat di kiri daripada kiraan di kanan. Perbezaan ini hanya menggambarkan pemerhatian yang disimpan.',
    choose: 'Pilih pasangan kiri dan kanan',
    left: 'Kiri',
    right: 'Kanan',
    delta: 'Kanan tolak kiri',
    noSharedPlatform: 'Kedua-dua ahli ini tiada platform bersama.'
  }
}

export function experimentPairwiseCopyFor(locale) {
  return Object.hasOwn(experimentPairwiseCopy, locale) ? experimentPairwiseCopy[locale] : experimentPairwiseCopy.en
}
