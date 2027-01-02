const copy = {
  en: {
    editionDates: 'The recording date alone cannot establish when this edition took effect or whether it was replaced. Check the source before citing it.',
    newerName: 'The list contains a later entry with this name. Compare both editions for corrections.',
    choosePassages: 'Select at least one passage or search the whole edition.',
    refreshing: 'Saved. Refreshing the source list…',
    refreshFailed: 'Saved. The list could not refresh. Reload the list once, without uploading again.',
    outside: 'Saved. This edition is outside the current list. Open it here or refresh the list.',
    editionScope: 'Results refer to this edition only. For current or historical claims, check the research date and competing evidence.',
    title: 'Inspect source revision',
    hint: 'Enter the saved revision UUID to open the retained text and passages.',
    invalid: 'Enter a source revision UUID in lowercase.',
    notFound: 'This source revision was not found in the current connection.'
  },
  zh: {
    editionDates: '仅凭记录时间无法确认此版本的生效日期或是否已被替换。引用前请核查来源。',
    newerName: '列表中有较晚记录的同名来源。请对照两个版本，检查是否有更正。',
    choosePassages: '请选择至少一个片段，或搜索整个版本。',
    refreshing: '已保存。正在刷新源材料列表…',
    refreshFailed: '已保存。列表未能刷新。请重新加载列表，无需再次上传。',
    outside: '已保存。当前列表未包含此版本。请在此打开或刷新列表。',
    editionScope: '仅搜索此版本。核实时效性或历史结论时，请检查研究日期和相反证据。',
    title: '查看源材料修订版',
    hint: '输入已保存的修订版 UUID，以查看保留的文本和片段。',
    invalid: '请输入小写的源材料修订版 UUID。',
    notFound: '在当前连接中找不到此源材料修订版。'
  },
  ms: {
    editionDates: 'Tarikh rekod sahaja tidak menentukan tarikh kuat kuasa edisi ini atau sama ada ia telah diganti. Semak sumber sebelum memetiknya.',
    newerName: 'Senarai ini mengandungi rekod lebih baharu dengan nama yang sama. Bandingkan kedua-dua edisi untuk menyemak pembetulan.',
    choosePassages: 'Pilih sekurang-kurangnya satu petikan atau cari dalam seluruh edisi.',
    refreshing: 'Disimpan. Senarai sumber sedang dimuat semula…',
    refreshFailed: 'Disimpan. Muat semula senarai tanpa memuat naik fail lagi.',
    outside: 'Disimpan. Edisi ini tiada dalam senarai semasa. Buka di sini atau muat semula senarai.',
    editionScope: 'Carian terhad kepada edisi ini. Untuk dakwaan semasa atau sejarah, semak tarikh penyelidikan dan bukti yang bercanggah.',
    title: 'Periksa semakan sumber',
    hint: 'Masukkan UUID semakan yang disimpan untuk membuka teks dan petikan tersimpan.',
    invalid: 'Masukkan UUID semakan sumber dalam huruf kecil.',
    notFound: 'Semakan sumber ini tidak ditemui dalam sambungan semasa.'
  }
}

export const sourceRevisionRecoveryCopyFor = locale => Object.hasOwn(copy, locale) ? copy[locale] : copy.en
