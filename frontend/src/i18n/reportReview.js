import { investigationCopy } from './investigation.js'

// Keep the investigation vocabulary for sources, dates, locations and costs.
const locales = ['en', 'zh', 'ms', 'es', 'fr', 'pt', 'ru', 'de']
const messages = Object.fromEntries(locales.map(locale => [locale, { ...investigationCopy(locale) }]))
const rows = `
verifyFile|Verify saved JSON|验证已保存的 JSON|Sahkan JSON tersimpan|Verificar JSON guardado|Vérifier le JSON enregistré|Verificar JSON salvo|Проверить сохранённый JSON|Gespeichertes JSON prüfen
verifiedFile|Matches the authorized record|与授权记录一致|Sepadan dengan rekod yang dibenarkan|Coincide con el registro autorizado|Correspond au dossier autorisé|Corresponde ao registro autorizado|Совпадает с доступной записью|Entspricht dem autorisierten Eintrag
invalidFile|File differs from the current record|文件与当前记录不同|Fail berbeza daripada rekod semasa|El archivo difiere del registro actual|Le fichier diffère du dossier actuel|O arquivo difere do registro atual|Файл отличается от текущей записи|Datei weicht vom aktuellen Eintrag ab
otherRefs|Add supporting or opposing evidence|添加支持或反对证据|Tambah bukti sokongan atau bantahan|Añadir pruebas a favor o en contra|Ajouter des preuves favorables ou contraires|Adicionar evidências favoráveis ou contrárias|Добавить доказательства за или против|Weitere Belege oder Gegenbelege hinzufügen
fixedScope|The challenge uses the same investigations. To change the evidence, plan a revision.|质疑将使用相同的调查。要更改证据，请制定修订计划。|Cabaran menggunakan siasatan yang sama. Rancang semakan untuk menukar bukti.|La objeción usa las mismas investigaciones. Para cambiar las pruebas, planifica una revisión.|L’objection porte sur les mêmes enquêtes. Planifiez une révision pour modifier les preuves.|A contestação usa as mesmas investigações. Planeje uma revisão para alterar as evidências.|Возражение основано на тех же исследованиях. Для изменения доказательств запланируйте пересмотр.|Der Einwand nutzt dieselben Untersuchungen. Für andere Belege planen Sie eine Überarbeitung.
newScope|This record has no pinned investigation. Review a new evidence plan before continuing.|此记录未绑定调查。请先审阅新的证据计划。|Rekod ini tiada siasatan terpaut. Semak pelan bukti baharu dahulu.|No hay investigaciones vinculadas. Revisa un nuevo plan de pruebas antes de continuar.|Aucune enquête liée. Vérifiez le nouveau plan de preuves avant de poursuivre.|Sem investigação vinculada. Revise um novo plano de evidências antes de continuar.|Нет привязанного исследования. Сначала проверьте новый план сбора доказательств.|Keine verknüpfte Untersuchung. Prüfen Sie zuerst einen neuen Plan für die Belege.
legacy|Earlier record. Only the references shown here are available for review.|早期记录。只能审阅此处显示的引用。|Rekod terdahulu. Hanya rujukan yang dipaparkan boleh disemak.|Registro anterior. Solo se pueden revisar las referencias mostradas.|Ancien dossier. Seules les références affichées sont disponibles.|Registro anterior. Só é possível revisar as referências exibidas.|Ранняя запись. Для оценки доступны только указанные ссылки.|Älterer Eintrag. Nur die angezeigten Belege können geprüft werden.
cancel|Cancel generation|取消生成|Batalkan penjanaan|Cancelar generación|Annuler la génération|Cancelar geração|Отменить генерацию|Generierung abbrechen
reserved|Reserved|已预留|Ditempah|Reservado|Réservé|Reservado|Зарезервировано|Reserviert
uncertain|Outcome uncertain. Allowance held.|结果不确定，额度仍预留。|Hasil tidak pasti. Baki masih ditempah.|Resultado incierto. Saldo retenido.|Résultat incertain. Budget réservé.|Resultado incerto. Saldo retido.|Исход неизвестен. Средства зарезервированы.|Ergebnis unklar. Budget bleibt reserviert.
completed|Generation complete|生成完成|Penjanaan selesai|Generación completada|Génération terminée|Geração concluída|Генерация завершена|Generierung abgeschlossen
refused|Request stopped|请求已停止|Permintaan dihentikan|Solicitud detenida|Demande arrêtée|Solicitação interrompida|Запрос остановлен|Anfrage gestoppt
executed|Executed|已执行|Dilaksanakan|Ejecutada|Exécuté|Executado|Выполнено|Ausgeführt
empty|No results|无结果|Tiada hasil|Sin resultados|Aucun résultat|Sem resultados|Нет результатов|Keine Ergebnisse
event|Recorded event|已记录事件|Peristiwa direkodkan|Evento registrado|Événement enregistré|Evento registrado|Записанное событие|Aufgezeichnetes Ereignis
relationship|Relationship|关系|Hubungan|Relación|Relation|Relação|Связь|Beziehung
calculation|Calculation|计算|Pengiraan|Cálculo|Calcul|Cálculo|Расчёт|Berechnung
interpretation|Interpretation|解读|Tafsiran|Interpretación|Interprétation|Interpretação|Толкование|Auslegung
fact|Factual statement|事实陈述|Pernyataan fakta|Afirmación de hecho|Énoncé factuel|Declaração factual|Фактическое утверждение|Tatsachenbehauptung
verified|Verified references|已核实引用|Rujukan disahkan|Referencias verificadas|Références vérifiées|Referências verificadas|Проверенные ссылки|Geprüfte Belege
showPassage|Show in full text|在全文中查看|Tunjuk dalam teks penuh|Ver en el texto completo|Voir dans le texte intégral|Ver no texto completo|Показать в тексте|Im Volltext anzeigen
showEvidence|All evidence|全部证据|Semua bukti|Todas las pruebas|Toutes les preuves|Todas as evidências|Все доказательства|Alle Belege
title|Challenge a report|质疑报告|Semak dan cabar laporan|Cuestionar un informe|Contester un rapport|Contestar um relatório|Оспорить отчёт|Bericht hinterfragen
newReport|New investigation|新调查|Siasatan baharu|Nueva investigación|Nouvelle enquête|Nova investigação|Новое исследование|Neue Untersuchung
recent|Saved reports and challenges|已保存的报告与质疑|Laporan dan cabaran tersimpan|Informes y objeciones guardados|Rapports et objections enregistrés|Relatórios e contestações salvos|Сохранённые отчёты и возражения|Gespeicherte Berichte und Einwände
loadSaved|Load saved records|加载保存的记录|Muat rekod tersimpan|Cargar registros guardados|Charger les dossiers enregistrés|Carregar registros salvos|Загрузить сохранённые записи|Gespeicherte Einträge laden
compareVersion|Compare versions|比较版本|Bandingkan versi|Comparar versiones|Comparer les versions|Comparar versões|Сравнить версии|Versionen vergleichen
parent|Previous version|上一版本|Versi sebelumnya|Versión anterior|Version précédente|Versão anterior|Предыдущая версия|Vorherige Fassung
currentVersion|Open version|当前版本|Versi semasa|Versión actual|Version ouverte|Versão atual|Текущая версия|Aktuelle Fassung
added|Added|新增|Ditambah|Añadido|Ajout|Adicionado|Добавлено|Hinzugefügt
removed|Removed|移除|Dibuang|Eliminado|Retrait|Removido|Удалено|Entfernt
opId|Operation ID|操作 ID|ID operasi|ID de operación|ID d’opération|ID da operação|ID операции|Vorgangs-ID
pin|Include|加入|Sertakan|Incluir|Inclure|Incluir|Включить|Einbeziehen
unpin|Exclude|排除|Kecualikan|Excluir|Exclure|Excluir|Исключить|Ausschließen
pinHint|Include 1–8 saved investigations in order. Only these records provide evidence for the new answer.|依次加入 1–8 项已保存的调查。新回答仅使用这些记录中的证据。|Sertakan 1–8 siasatan tersimpan mengikut urutan. Hanya rekod ini membekalkan bukti untuk jawapan baharu.|Incluye de 1 a 8 investigaciones guardadas en orden. Solo estos registros aportan pruebas para la nueva respuesta.|Ajoutez 1 à 8 enquêtes enregistrées dans l’ordre. Seules ces données serviront de preuves pour la nouvelle réponse.|Inclua de 1 a 8 investigações salvas em ordem. Apenas esses registros fornecem evidências para a nova resposta.|Добавьте по порядку от 1 до 8 сохранённых исследований. Только эти записи служат доказательствами для нового ответа.|Wählen Sie der Reihe nach 1–8 gespeicherte Untersuchungen aus. Nur diese Einträge liefern Belege für die neue Antwort.
language|Answer language|回答语言|Bahasa jawapan|Idioma de respuesta|Langue de la réponse|Idioma da resposta|Язык ответа|Antwortsprache
preview|Review plan|预览计划|Semak pelan|Revisar plan|Vérifier le plan|Revisar plano|Проверить план|Plan prüfen
confirm|Confirm and start generation|确认并开始生成|Sahkan dan mula menjana|Confirmar e iniciar generación|Confirmer et lancer la génération|Confirmar e iniciar geração|Подтвердить и запустить генерацию|Bestätigen und Generierung starten
model|Hosted model|托管模型|Model terhos|Modelo alojado|Modèle hébergé|Modelo hospedado|Облачная модель|Gehostetes Modell
ceiling|Maximum charge|最高费用|Caj maksimum|Cargo máximo|Coût maximal|Custo máximo|Предельная стоимость|Höchstbetrag
available|Available allowance|可用额度|Baki tersedia|Saldo disponible|Budget disponible|Saldo disponível|Доступный бюджет|Verfügbares Budget
calls|Model calls|模型调用次数|Panggilan model|Llamadas al modelo|Appels au modèle|Chamadas ao modelo|Вызовы модели|Modellaufrufe
lost|Reply missing. Check this operation before starting another.|未收到回复。开始其他操作前，请先检查此次操作。|Tiada balasan. Semak operasi ini sebelum memulakan yang lain.|Sin respuesta. Comprueba esta operación antes de iniciar otra.|Réponse manquante. Vérifiez cette opération avant d’en lancer une autre.|Sem resposta. Confira esta operação antes de iniciar outra.|Нет ответа. Проверьте эту операцию, прежде чем начать другую.|Antwort fehlt. Prüfen Sie den Vorgang, bevor Sie einen weiteren starten.
revoked|Access or evidence changed. Reopen the record to check again.|访问权限或证据已变更。请重新打开记录以核查。|Akses atau bukti berubah. Buka semula rekod untuk menyemak.|El acceso o las pruebas cambiaron. Vuelve a abrir el registro.|L’accès ou les preuves ont changé. Rouvrez le dossier.|O acesso ou as evidências mudaram. Reabra o registro.|Доступ или доказательства изменились. Откройте запись заново.|Zugriff oder Belege geändert. Öffnen Sie den Eintrag erneut.
stale|The review changed. Reopen it before reassessing.|审阅已变更。请重新打开后再评估。|Semakan berubah. Buka semula sebelum menilai semula.|La revisión cambió. Ábrela de nuevo antes de reevaluar.|L’évaluation a changé. Rouvrez-la avant de réévaluer.|A avaliação mudou. Reabra antes de reavaliar.|Оценка изменилась. Откройте её заново перед повторной оценкой.|Die Bewertung hat sich geändert. Öffnen Sie sie vor der Neubewertung erneut.
challenge|Challenge claim|质疑主张|Cabar dakwaan|Cuestionar afirmación|Contester l’affirmation|Contestar afirmação|Оспорить утверждение|Aussage hinterfragen
revisionAction|Revise report|修订报告|Semak semula laporan|Revisar informe|Réviser le rapport|Revisar relatório|Пересмотреть отчёт|Bericht überarbeiten
reasonForRevision|Reason and requested change|修订原因与要求|Sebab dan perubahan diminta|Motivo y cambio solicitado|Motif et modification souhaitée|Motivo e alteração solicitada|Причина и требуемое изменение|Grund und gewünschte Änderung
claim|Claim|主张|Dakwaan|Afirmación|Affirmation|Afirmação|Утверждение|Aussage
claims|Claims|主张列表|Dakwaan|Afirmaciones|Affirmations|Afirmações|Утверждения|Aussagen
section|Section|章节|Bahagian|Sección|Section|Seção|Раздел|Abschnitt
find|Find exact text|查找原文|Cari teks tepat|Buscar texto exacto|Rechercher le texte exact|Localizar texto exato|Найти точный текст|Genauen Text suchen
all|All|全部|Semua|Todo|Tout|Tudo|Все|Alle
disputed|Disputed|有争议|Dipertikaikan|En disputa|Contesté|Contestado|Спорные|Strittig
unreviewed|Unreviewed|未审阅|Belum disemak|Sin revisar|Non évalué|Sem avaliação|Без оценки|Ungeprüft
supported|Supported|有依据|Disokong|Respaldada|Étayée|Sustentada|Подтверждено|Belegt
contradicted|Contradicted|与证据矛盾|Bercanggah|Contradicha|Contredite|Contradita|Опровергнуто|Widerlegt
insufficient|Insufficient evidence|证据不足|Bukti tidak mencukupi|Pruebas insuficientes|Preuves insuffisantes|Evidências insuficientes|Недостаточно данных|Unzureichende Belege
back|Back to claim|返回主张|Kembali ke dakwaan|Volver a la afirmación|Revenir à l’affirmation|Voltar à afirmação|К утверждению|Zurück zur Aussage
fullText|Full text|全文|Teks penuh|Texto completo|Texte intégral|Texto completo|Полный текст|Volltext
limitations|Limitations|限制|Batasan|Limitaciones|Limites|Limitações|Ограничения|Einschränkungen
noRefs|No linked references|无关联引用|Tiada rujukan terpaut|Sin referencias vinculadas|Aucune référence liée|Sem referências vinculadas|Нет связанных ссылок|Keine verknüpften Belege
references|References|引用|Rujukan|Referencias|Références|Referências|Ссылки|Belege
verdict|Overall judgment|总体判断|Penilaian keseluruhan|Juicio global|Avis global|Avaliação geral|Общая оценка|Gesamturteil
reason|Reason|理由|Sebab|Motivo|Motif|Motivo|Причина|Begründung
save|Save assessment|保存评估|Simpan penilaian|Guardar evaluación|Enregistrer l’évaluation|Salvar avaliação|Сохранить оценку|Bewertung speichern
savedAssessment|Assessment saved|已保存评估|Penilaian disimpan|Evaluación guardada|Évaluation enregistrée|Avaliação salva|Оценка сохранена|Bewertung gespeichert
reassess|Reassess|重新评估|Nilai semula|Reevaluar|Réévaluer|Reavaliar|Оценить заново|Neu bewerten
receipt|Receipt|回执|Resit|Comprobante|Reçu|Recibo|Квитанция|Beleg
tools|Tool history|工具调用记录|Sejarah alat|Historial de herramientas|Historique des outils|Histórico de ferramentas|История инструментов|Werkzeugverlauf
calculations|Calculations|计算|Pengiraan|Cálculos|Calculs|Cálculos|Расчёты|Berechnungen
details|Details|详情|Butiran|Detalles|Détails|Detalhes|Подробности|Details
parameters|Parameters|参数|Parameter|Parámetros|Paramètres|Parâmetros|Параметры|Parameter
exportReviewed|Download reviewed record|下载审阅记录|Muat turun rekod semakan|Descargar registro revisado|Télécharger le dossier évalué|Baixar registro revisado|Скачать запись с оценками|Geprüften Eintrag herunterladen
`
for (const row of rows.trim().split('\n')) {
  const [key, ...labels] = row.split('|')
  if (labels.length !== locales.length || labels.some(label => !label)) throw new Error('Invalid review translation')
  locales.forEach((locale, i) => { messages[locale][key] = labels[i] })
}

export function reportReviewCopy(locale) {
  return Object.hasOwn(messages, locale) ? messages[locale] : messages.en
}
