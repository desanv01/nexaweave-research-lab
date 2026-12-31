// Each row is one operator message in en, zh, ms, es, fr, pt, ru, de order.
const locales = ['en', 'zh', 'ms', 'es', 'fr', 'pt', 'ru', 'de']
const messages = Object.fromEntries(locales.map(locale => [locale, {}]))
const rows = `
shared_neighbor|Shared target|共同目标|Sasaran bersama|Destino común|Cible commune|Destino comum|Общая цель|Gemeinsames Ziel
sourceHistory|Original passages recorded by the cutoff. Their effective dates are unverified.|截至所选时间已记录的原文。生效日期尚未核实。|Petikan asal direkodkan sebelum atau pada had masa. Tarikh kuat kuasa belum disahkan.|Pasajes originales registrados hasta la fecha de corte. Su vigencia no está verificada.|Extraits originaux enregistrés à la date limite. Leur date d’effet reste à vérifier.|Trechos originais registrados até a data de corte. A vigência não foi verificada.|Исходные отрывки, записанные к указанному сроку. Даты вступления в силу не подтверждены.|Bis zum Stichtag erfasste Originalauszüge. Die Gültigkeitsdaten sind ungeprüft.
quoteLanguage|Answers quote the original passage in its own language. If there is no supporting passage, no answer is given.|回答直接引用原文，保留原文语言。没有支持性段落时不作答。|Jawapan memetik petikan asal dalam bahasa sumber. Tanpa petikan sokongan, tiada jawapan diberikan.|Las respuestas citan el pasaje en su idioma original. Sin un pasaje que las respalde, no se ofrece respuesta.|Les réponses citent le passage dans sa langue d’origine. Sans passage à l’appui, aucune réponse n’est fournie.|As respostas citam o trecho no idioma original. Sem trecho de apoio, não há resposta.|Ответ цитирует отрывок на языке оригинала. Без подтверждающего отрывка ответ не предоставляется.|Antworten zitieren die Passage in der Originalsprache. Ohne Beleg gibt es keine Antwort.
title|Investigate changes|调查变化|Siasat perubahan|Investigar cambios|Étudier les changements|Investigar alterações|Исследовать изменения|Änderungen untersuchen
anchor|Linked passage|关联段落|Petikan terpaut|Pasaje vinculado|Extrait lié|Trecho vinculado|Связанный отрывок|Verknüpfter Auszug
current|Current result|当前结果|Hasil semasa|Resultado actual|Résultat actif|Resultado atual|Текущий результат|Aktuelles Ergebnis
other|Comparison|对比结果|Perbandingan|Comparación|Comparaison|Comparação|Сравнение|Vergleich
restore|Load saved answers|加载已保存的回答|Muat jawapan tersimpan|Cargar respuestas guardadas|Charger les réponses enregistrées|Carregar respostas salvas|Загрузить сохранённые ответы|Gespeicherte Antworten laden
note|Use a source layer alone for selected passages or hosted answers.|仅使用来源图层来选择段落或请求托管回答。|Gunakan lapisan sumber sahaja untuk petikan terpilih atau jawapan terhos.|Usa solo fuentes para pasajes seleccionados o respuestas alojadas.|Utilisez seulement les sources pour les extraits sélectionnés ou les réponses hébergées.|Use apenas fontes para trechos selecionados ou respostas hospedadas.|Для выбранных отрывков и внешней модели используйте только источники.|Für ausgewählte Auszüge oder externe Antworten nur Quellen verwenden.
scope|Active scope|当前范围|Skop aktif|Ámbito activo|Périmètre actif|Escopo ativo|Область поиска|Aktive Auswahl
missing|Original unavailable for this revision.|此版本没有可用原件。|Fail asal tidak tersedia untuk semakan ini.|Original no disponible para esta revisión.|Original indisponible pour cette révision.|Original indisponível para esta revisão.|Оригинал для этой редакции недоступен.|Original für diese Fassung nicht verfügbar.
load|Load available layers|加载可用图层|Muat lapisan tersedia|Cargar capas disponibles|Charger les couches disponibles|Carregar camadas disponíveis|Загрузить доступные слои|Verfügbare Ebenen laden
layers|Layers (1–5)|图层（1–5）|Lapisan (1–5)|Capas (1–5)|Couches (1–5)|Camadas (1–5)|Слои (1–5)|Ebenen (1–5)
source|Source|来源|Sumber|Fuente|Source|Fonte|Источник|Quelle
assumption|Assumption|假设|Andaian|Supuesto|Hypothèse|Hipótese|Предположение|Annahme
inference|Inference|推断|Inferens|Inferencia|Déduction|Inferência|Вывод|Schlussfolgerung
simulation|Simulation|模拟|Simulasi|Simulación|Simulation|Simulação|Моделирование|Simulation
analysis|Analysis|分析|Analisis|Análisis|Analyse|Análise|Анализ|Analyse
run|Run|运行|Larian|Ejecución|Exécution|Execução|Запуск|Lauf
branch|Branch|分支|Cabang|Rama|Branche|Ramo|Ветка|Zweig
question|Question|问题|Soalan|Pregunta|Question|Pergunta|Вопрос|Frage
method|Ranking|排序|Kedudukan|Clasificación|Classement|Classificação|Ранжирование|Rangfolge
lexical|Word match|文字匹配|Padanan kata|Coincidencia de palabras|Correspondance de mots|Palavras coincidentes|По словам|Wortabgleich
embedding|Local embeddings|本地嵌入|Pembenaman setempat|Vectores locales|Vecteurs locaux|Vetores locais|Локальные векторы|Lokale Vektoren
graph|Relationships|关系|Hubungan|Relaciones|Relations|Relações|Связи|Beziehungen
hybrid|Hybrid|混合|Hibrid|Híbrida|Hybride|Híbrida|Гибридное|Hybrid
reranked|Reranked|重新排序|Disusun semula|Reordenada|Reclassé|Reordenada|Повторное ранжирование|Neu gewichtet
limit|Results (1–20)|结果（1–20）|Hasil (1–20)|Resultados (1–20)|Résultats (1–20)|Resultados (1–20)|Результаты (1–20)|Ergebnisse (1–20)
effective|Effective at|生效时间|Berkuat kuasa pada|Vigente el|En vigueur le|Vigente em|Действует на|Gültig am
known|Known by|截至此时已知|Diketahui sehingga|Conocido hasta|Connu au|Conhecido até|Известно к|Bekannt bis
clocks|Leave both blank for now. One date sets both clocks.|留空则使用当前时间。仅填一个日期时两者相同。|Kosongkan kedua-duanya untuk masa kini. Satu tarikh menetapkan kedua-duanya.|En blanco se usa el presente. Una fecha fija ambas.|Sans date, le présent est utilisé. Une date fixe les deux.|Em branco, usa a hora atual. Uma data define ambas.|Без дат используется текущее время. Одна дата задаёт оба значения.|Leer lassen für jetzt. Ein Datum gilt für beide Felder.
more|Path and simulation filters|路径和模拟筛选|Penapis laluan dan simulasi|Filtros de rutas y simulación|Filtres de parcours et de simulation|Filtros de caminhos e simulação|Фильтры пути и моделирования|Pfad- und Simulationsfilter
start|From|起点|Dari|Desde|Départ|Origem|Откуда|Von
end|To|终点|Ke|Hasta|Arrivée|Destino|Куда|Nach
round|Round|轮次|Pusingan|Ronda|Tour|Rodada|Раунд|Runde
platform|Platform|平台|Platform|Plataforma|Plateforme|Plataforma|Платформа|Plattform
selected|Only selected passages (1–100)|仅选中段落（1–100）|Petikan terpilih sahaja (1–100)|Solo pasajes seleccionados (1–100)|Extraits sélectionnés seuls (1–100)|Só trechos selecionados (1–100)|Только выбранные отрывки (1–100)|Nur gewählte Auszüge (1–100)
investigate|Find evidence|查找证据|Cari bukti|Buscar pruebas|Chercher des preuves|Buscar evidências|Найти свидетельства|Belege suchen
saved|Saved investigations|已保存的调查|Siasatan tersimpan|Investigaciones guardadas|Recherches enregistrées|Investigações salvas|Сохранённые исследования|Gespeicherte Untersuchungen
reopen|Reopen|重新打开|Buka semula|Reabrir|Rouvrir|Reabrir|Открыть заново|Erneut öffnen
compare|Compare with this result|与此结果比较|Bandingkan dengan hasil ini|Comparar con este resultado|Comparer à ce résultat|Comparar com este resultado|Сравнить с этим результатом|Mit diesem Ergebnis vergleichen
close|Close|关闭|Tutup|Cerrar|Fermer|Fechar|Закрыть|Schließen
loading|Checking access and evidence…|正在检查权限和证据…|Menyemak akses dan bukti…|Comprobando acceso y pruebas…|Vérification des accès et des preuves…|Verificando acesso e evidências…|Проверяем доступ и свидетельства…|Zugriff und Belege werden geprüft…
invalid|Check dates, layers and selections.|请检查日期、图层和选择。|Semak tarikh, lapisan dan pilihan.|Comprueba fechas, capas y selecciones.|Vérifiez les dates, couches et sélections.|Verifique datas, camadas e seleções.|Проверьте даты, слои и выбор.|Daten, Ebenen und Auswahl prüfen.
denied|Access changed. Reload layers.|访问权限已变更，请重新加载图层。|Akses berubah. Muat semula lapisan.|Cambió el acceso. Recarga las capas.|Accès modifié. Rechargez les couches.|Acesso alterado. Recarregue as camadas.|Доступ изменён. Обновите слои.|Zugriff geändert. Ebenen neu laden.
failed|Could not verify the result. Check the saved operation before retrying.|无法验证结果。重试前请检查已保存的操作。|Hasil tidak dapat disahkan. Semak operasi tersimpan sebelum mencuba lagi.|No se verificó el resultado. Revisa la operación guardada antes de reintentar.|Résultat non vérifié. Vérifiez l’opération enregistrée avant de réessayer.|Resultado não verificado. Confira a operação salva antes de tentar novamente.|Не удалось проверить результат. Перед повтором проверьте сохранённую операцию.|Ergebnis nicht verifiziert. Vor erneutem Versuch gespeicherten Vorgang prüfen.
busy|Index busy. Try again later.|索引忙，请稍后重试。|Indeks sibuk. Cuba lagi kemudian.|Índice ocupado. Reintenta más tarde.|Index occupé. Réessayez plus tard.|Índice ocupado. Tente mais tarde.|Индекс занят. Повторите позже.|Index belegt. Später erneut versuchen.
unavailable|Unavailable|不可用|Tidak tersedia|No disponible|Indisponible|Indisponível|Недоступно|Nicht verfügbar
evidence|Evidence|证据|Bukti|Pruebas|Preuves|Evidências|Свидетельства|Belege
paths|Paths|路径|Laluan|Rutas|Parcours|Caminhos|Пути|Pfade
history|History|历史|Sejarah|Historial|Historique|Histórico|История|Verlauf
competing|Conflicting accounts|存在冲突的说法|Keterangan bercanggah|Versiones contradictorias|Versions contradictoires|Relatos conflitantes|Противоречивые версии|Widersprüchliche Angaben
incomplete_scan|Incomplete scan|扫描不完整|Imbasan tidak lengkap|Análisis incompleto|Examen incomplet|Análise incompleta|Неполная проверка|Unvollständige Prüfung
insufficient_evidence|Insufficient evidence|证据不足|Bukti tidak mencukupi|Pruebas insuficientes|Preuves insuffisantes|Evidências insuficientes|Недостаточно свидетельств|Unzureichende Belege
evidence_unavailable|Supporting evidence unavailable|支持证据不可用|Bukti sokongan tidak tersedia|Pruebas de apoyo no disponibles|Justificatifs indisponibles|Evidências de apoio indisponíveis|Подтверждение недоступно|Belege nicht verfügbar
candidate|Candidate path|候选路径|Laluan calon|Ruta candidata|Parcours possible|Caminho possível|Возможный путь|Möglicher Pfad
alternatives|Alternative paths|备选路径|Laluan alternatif|Rutas alternativas|Autres parcours|Caminhos alternativos|Альтернативные пути|Alternative Pfade
no_route|No path found in this scope|此范围内未找到路径|Tiada laluan dalam skop ini|Sin ruta en este ámbito|Aucun parcours dans ce périmètre|Nenhum caminho neste escopo|В этих пределах путь не найден|Kein Pfad in dieser Auswahl
not_requested|Select both endpoints to search for paths.|选择两个端点以搜索路径。|Pilih kedua-dua titik untuk mencari laluan.|Selecciona ambos extremos para buscar rutas.|Choisissez les deux extrémités pour chercher un parcours.|Selecione os dois extremos para buscar caminhos.|Выберите обе точки для поиска пути.|Für die Pfadsuche beide Endpunkte wählen.
both_hops_match|Words match both links|两段关系均匹配|Kedua-dua pautan sepadan|Palabras en ambos enlaces|Mots présents sur les deux liens|Palavras nos dois elos|Слова совпали в обеих связях|Worttreffer bei beiden Verbindungen
single_hop_match|Words match one link|仅一段关系匹配|Satu pautan sepadan|Palabras en un enlace|Mots présents sur un lien|Palavras em um elo|Слова совпали в одной связи|Worttreffer bei einer Verbindung
no_question_match|No matching words|无匹配词|Tiada kata sepadan|Sin palabras coincidentes|Aucun mot commun|Sem palavras coincidentes|Нет совпадающих слов|Keine Worttreffer
continue|Continue from here|从此处继续|Teruskan dari sini|Continuar desde aquí|Continuer ici|Continuar daqui|Продолжить отсюда|Von hier weiter
coverage|Coverage|覆盖情况|Liputan|Cobertura|Couverture|Cobertura|Охват|Abdeckung
scanned|Scanned|已扫描|Diimbas|Revisado|Examinés|Analisados|Проверено|Geprüft
eligible|Eligible|符合条件|Layak|Admisible|Admissibles|Elegíveis|Допущено|Zulässig
excluded|Excluded|已排除|Dikecualikan|Excluido|Exclus|Excluídos|Исключено|Ausgeschlossen
unknown|Unknown|未知|Tidak diketahui|Desconocido|Inconnu|Desconhecido|Неизвестно|Unbekannt
pending|Awaiting graph update|等待图更新|Menunggu kemas kini graf|Esperando actualización del grafo|Mise à jour du graphe en attente|Aguardando atualização do grafo|Ожидается обновление графа|Graphaktualisierung ausstehend
rank|Rank|排名|Kedudukan|Posición|Rang|Posição|Место|Rang
score|Score|分值|Skor|Puntos|Score|Pontuação|Баллы|Punktzahl
review|Check the excerpt before drawing conclusions.|请先核对摘录再下结论。|Semak petikan sebelum membuat kesimpulan.|Verifica el pasaje antes de sacar conclusiones.|Vérifiez l’extrait avant de conclure.|Confira o trecho antes de concluir.|Проверьте отрывок перед выводами.|Vor Schlussfolgerungen Auszug prüfen.
revision|Revision|版本|Semakan|Revisión|Révision|Revisão|Редакция|Fassung
page|Page|页|Halaman|Página|Page|Página|Страница|Seite
original|Download original|下载原件|Muat turun asal|Descargar original|Télécharger l’original|Baixar original|Скачать оригинал|Original herunterladen
block|Block|块|Blok|Bloque|Bloc|Bloco|Блок|Block
cell|Table / row / cell|表格／行／单元格|Jadual / baris / sel|Tabla / fila / celda|Tableau / ligne / cellule|Tabela / linha / célula|Таблица / строка / ячейка|Tabelle / Zeile / Zelle
recorded|Recorded|已记录|Direkodkan|Registrado|Enregistré|Registrado|Записано|Erfasst
until|Valid until|有效期至|Sah hingga|Vigente hasta|Valable jusqu’au|Válido até|Действует до|Gültig bis
expired|Invalidation recorded|失效记录时间|Pembatalan direkodkan|Invalidación registrada|Invalidation enregistrée|Invalidação registrada|Отмена записана|Aufhebung erfasst
report|Evidence report|证据报告|Laporan bukti|Informe de pruebas|Rapport de preuves|Relatório de evidências|Отчёт о свидетельствах|Belegbericht
download|Download|下载|Muat turun|Descargar|Télécharger|Baixar|Скачать|Herunterladen
ask|Ask a follow-up|追问|Tanya soalan susulan|Hacer otra pregunta|Poser une autre question|Fazer outra pergunta|Уточнить|Nachfragen
generate|Request hosted answer|请求托管模型回答|Minta jawapan terhos|Solicitar respuesta alojada|Demander une réponse hébergée|Solicitar resposta hospedada|Запросить ответ у внешней модели|Antwort vom gehosteten Modell anfordern
held|Reserved|预留|Ditempah|Reservado|Réservé|Reservado|Зарезервировано|Reserviert
estimated|Estimated|估算|Anggaran|Estimado|Estimé|Estimado|Оценка|Geschätzt
retry|Check the same operation|检查同一操作|Semak operasi yang sama|Consultar la misma operación|Vérifier la même opération|Consultar a mesma operação|Проверить ту же операцию|Denselben Vorgang prüfen
`
for (const row of rows.trim().split('\n')) {
  const [key, ...values] = row.split('|')
  if (values.length !== locales.length || values.some(value => !value)) throw new Error('Invalid investigation translation')
  locales.forEach((locale, i) => { messages[locale][key] = values[i] })
}
export function investigationCopy(locale) {
  return Object.hasOwn(messages, locale) ? messages[locale] : messages.en
}
