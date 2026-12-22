// Use the interface locale only when starting a draft. A saved record owns its
// language, even when a different draft is being edited beside it.
export const outputLanguages = Object.freeze({ en: 'English', zh: '简体中文', ms: 'Bahasa Melayu' })
export const draftLanguage = locale => Object.hasOwn(outputLanguages, locale) ? locale : 'en'

const copy = {
  en: {
    language: 'Output language',
    en: 'English', zh: 'Simplified Chinese', ms: 'Malay',
    inherited: 'Replies in this interview use the language of the first answer. Start a new interview to change it.',
    newSummary: 'Create a summary in the selected language before asking follow-up questions. The saved report keeps its original language.',
  },
  zh: {
    language: '输出语言',
    en: '英语', zh: '简体中文', ms: '马来语',
    inherited: '本次访谈的回答沿用首次回答的语言。如需更改，请开始新访谈。',
    newSummary: '请先用所选语言生成摘要，再继续提问。已保存的报告保留原有语言。',
  },
  ms: {
    language: 'Bahasa output',
    en: 'Bahasa Inggeris', zh: 'Bahasa Cina Ringkas', ms: 'Bahasa Melayu',
    inherited: 'Jawapan dalam temu bual ini menggunakan bahasa jawapan pertama. Mulakan temu bual baharu untuk menukar bahasa.',
    newSummary: 'Sediakan ringkasan dalam bahasa yang dipilih sebelum mengajukan soalan susulan. Laporan tersimpan kekal dalam bahasa asal.',
  },
}
export const outputCopy = locale => copy[draftLanguage(locale)]
