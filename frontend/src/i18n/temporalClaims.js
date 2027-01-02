const temporalClaimMessages = {
  en: {
    history: 'Historical view of retained evidence',
    limited: 'This claim has an end date or a recorded invalidation. Check the date of your question and look for a correction.',
    unknown: 'No end date is shown. Check for a later correction before relying on this claim.',
    created_at: 'Recorded at',
    valid_at: 'Valid from',
    invalid_at: 'Valid until',
    expired_at: 'Invalidation recorded at',
  },
  zh: {
    history: '保留证据的历史视图',
    limited: '此主张有截止日期或失效记录。请核对问题所涉及的日期，并查找更正。',
    unknown: '未显示截止日期。采用此主张前请检查是否有后续更正。',
    created_at: '记录时间',
    valid_at: '生效时间',
    invalid_at: '失效时间',
    expired_at: '失效记录时间',
  },
  ms: {
    history: 'Paparan sejarah bukti tersimpan',
    limited: 'Dakwaan ini mempunyai tarikh tamat atau rekod pembatalan. Semak tarikh soalan anda dan cari pembetulan.',
    unknown: 'Tiada tarikh tamat dipaparkan. Semak pembetulan yang lebih baharu sebelum menggunakan dakwaan ini.',
    created_at: 'Masa direkodkan',
    valid_at: 'Sah mulai',
    invalid_at: 'Sah sehingga',
    expired_at: 'Masa ketidaksahan direkodkan',
  },
}

export function temporalClaimCopy(locale) {
  return temporalClaimMessages[locale] || temporalClaimMessages.en
}
