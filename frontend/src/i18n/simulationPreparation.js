function bridgeCopy(labels) {
  const choices = {
    source: { twitter: 'Twitter → Reddit', reddit: 'Reddit → Twitter' },
    distribution: { shared: labels.shared, source_only: labels.sourceOnly },
    transform: { verbatim: labels.verbatim, quote: labels.quote },
  }
  return {
    ...labels, choices,
    preview({ source, distribution, seed_index, enabled, transform, delay_rounds }) {
      return [
        labels.post(seed_index + 1) + ' · ' + choices.source[source],
        labels.distribution + ' · ' + choices.distribution[distribution],
        enabled ? choices.transform[transform] + ' · ' + (delay_rounds ? labels.before(delay_rounds + 1) : labels.immediate) : labels.off,
        labels.noText,
      ]
    },
  }
}
function liveCopy(labels) {
  const choices = {
    direction: { both: labels.both, twitter_to_reddit: 'Twitter → Reddit', reddit_to_twitter: 'Reddit → Twitter' },
    transform: labels.formats,
  }
  return {
    ...labels, choices,
    preview(policy, roster) {
      const actors = policy.actors === null ? labels.all(roster.length)
        : policy.actors.map(id => id + ' · ' + roster[id].name).join(', ')
      return [
        [labels.delivery, policy.enabled ? labels.earliest(policy.delay_rounds + 1) : labels.off],
        [labels.direction, choices.direction[policy.direction]],
        [labels.events, policy.events.map(key => labels.kinds[key]).join(', ')],
        [labels.actors, actors],
        [labels.transform, choices.transform[policy.transform]],
        ...['delay_rounds', 'max_per_round', 'max_hops'].map(key => [labels[key], policy[key]]),
      ]
    },
  }
}
export const preparationCopy = {
  en: {
    restore: {
      title: 'Reopen restored preparation', label: 'Restore receipt',
      hint: 'Paste the JSON from a successful restore with a Workbench handoff, or paste its result object.',
      inspect: 'Inspect the restored PDF in the Source Library first.',
      pending: 'Reading the restored receipt…', provenance: 'Restore provenance SHA-256', opened: 'Restored inputs are read-only. Launch is disabled.',
      invalid: 'Use the restore output with a Workbench handoff. Request the handoff with workbench_handoff set to true.',
      sourceMismatch: 'Inspect the PDF for this handoff in the Source Library, then paste the receipt again.',
      failed: 'The receipt could not be verified. Check the inspected source and paste its restore output again.',
    },
    pairedCheckpoint: {
      label: 'Latest round for paired capture', range: last => last === 1 ? '(round 1)' : `(rounds 1–${last})`,
      default: 'Use default (round 1 if eligible)',
      help: 'To choose a round, set the actor maximum to 2–8 and the run length to 2–24 rounds. Capture needs 2–8 prepared actors and enough time on the simulation clock. Live sharing is supported. Seed transfers and execution controls require an ordinary run. Choose the default to change seed transfers.',
      error: 'Choose a round before the final round with an actor maximum of 2–8, or restore the default.',
      preview: (cut, rounds, actors) => `Paired capture · ${actors} actors · Both platforms stop together by the end of round ${cut} of ${rounds}. ${cut > 1 ? 'You can request an earlier safe stop. ' : ''}The ordinary run keeps its original round limit.`,
      unavailable: 'Paired capture is unavailable for these settings or this roster. You can still review an ordinary run.',
      twitter: 'Twitter capture requires exactly two prepared actors, a one-round plan and enough time for another step.',
    },
    live: liveCopy({
      label: 'Set up live sharing between platforms', title: 'Live sharing rules',
      help: 'Share new activity from a paired run. Both platforms finish the round before transfers are scheduled. No extra model calls are made.',
      enabled: 'Deliver matching activity as new posts', off: 'Delivery off. The run keeps these rules without sharing any posts.',
      direction: 'Direction', both: 'Both ways', events: 'Activity to share',
      kinds: { CREATE_POST: 'Posts', CREATE_COMMENT: 'Comments', QUOTE_POST: 'Quotes', REPOST: 'Reposts' },
      transform: 'Destination post format',
      formats: { verbatim: 'Original text', quote: 'Attributed quote', summary: 'First sentence', paraphrase: 'Rule-based paraphrase', commentary: 'Simulated commentary' },
      actors: 'Source actor IDs', all: n => `All actors (${n})`,
      actorHelp: 'Leave blank for everyone or enter IDs separated by commas, starting at 0. Check the names in the reviewed plan before starting.',
      delay_rounds: 'Delay in rounds (1–23)', max_per_round: 'Posts per direction per round (1–8)', max_hops: 'Maximum crossings per chain (1–8)',
      limits: 'A one-round delay sends round 1 activity before round 2 decisions. Copies do not travel back automatically. Reactions can cross again up to the chain limit.',
      delivery: 'First possible delivery', earliest: n => `Before decisions in round ${n}, if round 1 has matching activity`,
      errors: {
        events: 'Select at least one activity type.',
        actors: 'Use unique whole numbers from 0 up to one less than the maximum actor count.',
        delay_rounds: 'Choose at least two rounds and a whole number from 1 to 23 below the round count.',
        max_per_round: 'Enter a whole number from 1 to 8.', max_hops: 'Enter a whole number from 1 to 8.',
      },
    }),
    passageContext: {
      title: 'Source text used for preparation', whole: 'Whole documents', selected: 'Selected passages',
      count: (selected, limit) => `${selected} of ${limit} passages selected`,
      position: (ordinal, count) => `Passage ${ordinal} of ${count}`, page: 'Page', preview: 'Preview excerpt',
      inspectAnchor: 'Inspect this document in the source library to use its passages.',
      unloaded: 'Load the retained passages for this document.', load: 'Load passages',
      loading: 'Loading passages…', loaded: 'Retained passages loaded.',
      empty: 'This document has no retained passages.', failed: 'The passages could not be loaded.', retry: 'Retry loading passages',
      required: 'Select at least one passage from this document.',
    },
    bridge: bridgeCopy({
      label: 'Control where a seed post appears',
      help: 'Choose the source first. It gets all original posts. Only the selected post changes on the destination, even when transfer is off. Use a fresh run.',
      source: 'Source → destination', distribution: 'Initial audience',
      shared: 'Both platforms', sourceOnly: 'Source only',
      ordinal: 'Generated seed post number (starts at 1)', post: n => `Seed post ${n}`,
      enabled: 'Have the same actor post one extra copy on the destination',
      transform: 'Transfer format', verbatim: 'Original text', quote: 'Quote with source platform and actor ID',
      delay: 'Delay (destination rounds)', delayHelp: 'Use 0 for initial seeding. A delay of N rounds posts before decisions in round N + 1. The simulation must reach that round.',
      immediate: 'At initial seeding', before: n => `Before destination decisions in round ${n}`,
      off: 'Transfer off', noText: 'The generated post must exist. Its text is unavailable in this view.',
    }),
    seedTransfer: {
      label: 'Copy a generated Twitter seed post to Reddit',
      help: 'Copies the selected post once after Twitter finishes. The actor and text stay the same, and existing seed posts are kept. The selected post must exist in the generated list.',
      ordinal: 'Generated Twitter seed post number (starts at 1)',
      error: 'Enter a positive whole number for the seed post.',
      delay: 'Delay (Reddit rounds)', delayHelp: 'Use 0 to transfer with the initial seeds. A delay of N rounds transfers before decisions in round N + 1.',
      delayError: 'Enter a whole number from 0 to 23 that is below the maximum round count.',
    },
    redditCheckpoint: {
      label: 'Prepare a Reddit checkpoint',
      help: 'Uses Reddit only and one round. Choose 2–8 actors. The post is seeded during capture and the comment is added during continuation.',
      poster: 'Seed post actor index (starts at 0)',
      post: 'Seed post text',
      comment: 'Continuation comment',
      maximumError: 'Enter an actor limit from 2 to 8.',
      posterError: 'Enter an actor index smaller than the actor limit.',
      textError: 'Enter 1–512 UTF-8 bytes of text without control characters.',
    },
    suggest: 'Suggest platforms', suggested: 'Suggested platforms are selected. You can change the settings before review.', suggestionUnclear: 'Platform choices are unchanged. Select the platforms you want to use.',
    configuration: {
      title: 'Saved scenario configuration',
      read: 'Read saved configuration',
      loaded: 'Saved configuration loaded.',
      effective: 'Effective native controls',
      proposals: 'Generated proposals',
      time: 'Time and activity',
      topics: 'Hot topics',
      platformControls: 'Platform settings',
      total_simulation_hours: 'Total simulation hours',
      minutes_per_round: 'Minutes per round',
      agents_per_hour_min: 'Minimum agents per hour',
      agents_per_hour_max: 'Maximum agents per hour',
      peak: 'Peak',
      off_peak: 'Off-peak',
      morning: 'Morning',
      work: 'Work',
      hours: 'Hours (0–23)',
      multiplier: 'Activity multiplier',
      viral_threshold: 'Viral threshold',
      recency_weight: 'Recency weight',
      popularity_weight: 'Popularity weight',
      relevance_weight: 'Relevance weight',
      echo_chamber_strength: 'Echo chamber strength',
      unavailable: 'No saved proposal is available.',
      none: 'None',
      omitted: 'Additional topics omitted ({count}).',
    },
    profiles: { title: 'Saved actor profiles', actor: 'Actor', choose: 'Select an actor', read: 'Read saved profiles',
      loaded: 'Saved profiles loaded.', handle: 'Handle', description: 'Description', persona: 'Persona', support: 'Retained evidence' },
    additionalSources: 'Additional retained documents', noAdditionalSources: 'Load the source library to choose other documents from this project.', frozenSources: 'Documents frozen in this preparation', sourcesHint: 'The inspected source stays first. Select other documents explicitly; their order follows the library. Each must have evidence linked to a selected actor or its relationships. The complete source set must fit the existing text and scenario context limits; oversized sets are refused.',
    reservation: 'The advertised ceiling reserves capacity under the shared spending cap. It is not a billed cost. Start explicitly requests preparation under the trusted operator authorization.',
    title: 'Simulation preparation', intro: 'Review a new source-bound plan, then explicitly schedule rich personas and scenario inputs.', source: 'Retained source', selectSource: 'Inspect an owned retained source in the source library first.', types: 'Actor types (none selected means all)', maximum: 'Maximum actors', seed: 'Native seed', platforms: 'Platforms', rounds: 'Maximum rounds', requirement: 'Simulation requirement', review: 'Review preparation', start: 'Start preparation', refresh: 'Refresh durable status', reset: 'Clear preparation view', actors: 'Selected actors', project: 'Project', revision: 'Project revision', operation: 'Operation', projection: 'Frozen projection SHA-256', digest: 'Plan SHA-256', ceiling: 'Conservative reservation ceiling (micro-USD)', disabled: 'Start is disabled: trusted model authorization and a concrete reservation ceiling are required.', assumptions: 'Rich personas and scenario details are model assumptions. Source references are evidence. Actors are the first eligible UUID-sorted nodes; the seed does not randomize actor selection or promise deterministic model output.', snapshot: 'This is a new frozen review, distinct from the synthetic population preview. The graph scan is not an atomic snapshot.', disconnected: 'Closing or disconnecting this view does not cancel durable preparation.', ready: 'Complete native inputs published. No simulation has executed and no report has been produced.', changed: 'Inputs changed. Review a new plan before Start. The previously started operation remains available for explicit Refresh.', lost: 'The Start reply was not confirmed. Refresh this same operation; do not start a duplicate.', pending: 'Request in progress…', files: 'Published artifact manifest', bytes: 'bytes', artifact: 'Artifact SHA-256', simulation: 'Prepared simulation ID', progress: 'Progress', recovered: 'Status for the previously started operation', states: { planned: 'Reviewed plan', queued: 'Queued', preparing: 'Preparing inputs', ready: 'Inputs ready', failed: 'Preparation failed', cancelled: 'Preparation cancelled', uncertain: 'Outcome uncertain' }, stages: { planned: 'Reviewed', queued: 'Queued', reading: 'Reading frozen source', generating_profiles: 'Generating rich personas', generating_config: 'Generating scenario', publishing: 'Publishing immutable inputs', ready: 'Published', failed: 'Failed', cancelled: 'Cancelled', uncertain: 'Uncertain' },
    errors: { invalid_request: 'Check the selected source and preparation options.', not_found: 'This owned operation or source was not found.', unauthorized: 'Authorization expired. Reconnect.', origin_denied: 'The protected connection was denied.', conflict: 'The plan or project revision changed, or Start was already attempted.', busy: 'The preparation service is busy.', tombstoned: 'This source binding is no longer available.', empty_selection: 'No eligible actors match these types.', result_too_large: 'The bounded preparation result is too large.', preparation_unavailable: 'Trusted preparation is unavailable on this host.', model_calls_disabled: 'Trusted model calls are disabled.', budget_denied: 'The shared spending cap denied the reservation.', preparation_failed: 'Preparation failed; no ready publication is authorized.', preparation_cancelled: 'Durable preparation was cancelled.', preparation_uncertain: 'The outcome is uncertain. Refresh; do not restart.', timeout: 'The request timed out. Refresh a started operation.', transport_failure: 'The reply was lost. Refresh a started operation.', invalid_reply: 'The reply did not match the complete preparation contract.', internal_error: 'The preparation service could not complete this request.' }
  },
  zh: {
    restore: {
      title: '重新打开已恢复的准备记录', label: '恢复回执',
      hint: '粘贴恢复成功后包含工作台交接信息的 JSON，或其中的 result 对象。',
      inspect: '请先在来源库查看已恢复的 PDF。',
      pending: '正在读取恢复回执…', provenance: '恢复来源 SHA-256', opened: '已恢复的输入为只读，无法启动。',
      invalid: '请使用包含工作台交接信息的恢复输出。将恢复请求中的 workbench_handoff 设为 true 即可获取。',
      sourceMismatch: '请在来源库查看与此交接信息对应的 PDF，再次粘贴回执。',
      failed: '无法验证回执。请核对已查看的来源，再次粘贴对应的恢复输出。',
    },
    pairedCheckpoint: {
      label: '双平台最晚保存检查点的轮次', range: last => last === 1 ? '（第 1 轮）' : `（第 1 至 ${last} 轮）`,
      default: '使用默认值（符合条件时为第 1 轮）',
      help: '如需选择轮次，请将角色上限设为 2 至 8，运行轮数设为 2 至 24。保存检查点需要 2 至 8 位已准备好的角色，且模拟时钟须覆盖全部轮次。支持实时分享。初始帖子转移和执行控制仅适用于普通运行。如需更改初始帖子转移，请先恢复默认轮次。',
      error: '请将角色上限设为 2 至 8 并选择最后一轮之前的轮次，或恢复默认值。',
      preview: (cut, rounds, actors) => `双平台检查点 · ${actors} 位角色 · 共 ${rounds} 轮，两个平台最迟在第 ${cut} 轮结束时一起停止。${cut > 1 ? '可请求提前安全停止。' : ''}普通运行保留原有轮数上限。`,
      unavailable: '当前设置或角色名单不支持双平台检查点。仍可审核普通运行。',
      twitter: 'Twitter 检查点要求刚好两位已准备好的角色、单轮方案，且模拟时钟须允许再执行一步。',
    },
    live: liveCopy({
      label: '设置跨平台实时分享', title: '实时分享规则',
      help: '分享双平台运行中新产生的动态。两个平台都结束本轮后才安排分享，无需额外调用模型。',
      enabled: '将符合条件的动态发布为新帖子', off: '已关闭发布。本次运行保留这些规则，但不会分享帖子。',
      direction: '分享方向', both: '双向', events: '分享的动态类型',
      kinds: { CREATE_POST: '帖子', CREATE_COMMENT: '评论', QUOTE_POST: '引用帖', REPOST: '转帖' },
      transform: '目标平台帖子格式',
      formats: { verbatim: '原文', quote: '注明出处的引用', summary: '首句摘要', paraphrase: '按规则改写', commentary: '模拟评论' },
      actors: '来源角色 ID', all: n => `全部角色（${n} 位）`,
      actorHelp: '留空表示全部角色。也可输入从 0 开始的角色 ID，用英文逗号分隔。启动前请在审核方案中核对姓名。',
      delay_rounds: '延迟轮数（1–23）', max_per_round: '每轮每个方向的帖子上限（1–8）', max_hops: '每条传播链的跨平台次数上限（1–8）',
      limits: '延迟一轮时，第 1 轮动态会在第 2 轮决策前送达。分享的帖子不会自动传回。对帖子的回应可继续跨平台传播，直至达到次数上限。',
      delivery: '最早送达时间', earliest: n => `若第 1 轮有符合条件的动态，则在第 ${n} 轮决策前送达`,
      errors: {
        events: '请至少选择一种动态类型。', actors: '请输入从 0 开始、小于角色上限且不重复的整数。',
        delay_rounds: '请设置至少两轮，并输入 1 至 23 之间且小于总轮数的整数。',
        max_per_round: '请输入 1 至 8 之间的整数。', max_hops: '请输入 1 至 8 之间的整数。',
      },
    }),
    passageContext: {
      title: '用于准备的来源文本', whole: '完整文档', selected: '选定片段',
      count: (selected, limit) => `已选 ${selected} 个片段，上限 ${limit} 个`,
      position: (ordinal, count) => `第 ${ordinal} 个片段，共 ${count} 个`, page: '页', preview: '预览摘录',
      inspectAnchor: '请在来源库中查看此文档以使用其片段。',
      unloaded: '加载此文档的保留片段。', load: '加载片段',
      loading: '正在加载片段…', loaded: '已加载保留片段。',
      empty: '此文档没有保留片段。', failed: '无法加载片段。', retry: '重试加载片段',
      required: '请从此文档中选择至少一个片段。',
    },
    bridge: bridgeCopy({
      label: '设置初始帖子的发布范围',
      help: '起始平台会收到全部原始帖子。即使关闭转发，初始发布范围也会影响所选帖子在目标平台上的显示，其他帖子不变。仅可用于全新运行。',
      source: '起始平台 → 目标平台', distribution: '初始发布范围',
      shared: '两个平台', sourceOnly: '仅起始平台',
      ordinal: '生成的初始帖子编号（从 1 开始）', post: n => `第 ${n} 条初始帖子`,
      enabled: '由同一角色在目标平台额外发布一次',
      transform: '转发格式', verbatim: '原文', quote: '引用原文并注明起始平台和角色 ID',
      delay: '延迟（目标平台轮数）', delayHelp: '输入 0 可随初始帖子一同发布。延迟 N 轮将在第 N + 1 轮决策前发布。模拟必须能运行到该轮。',
      immediate: '初始化时发布', before: n => `在目标平台第 ${n} 轮决策前发布`,
      off: '转发已关闭', noText: '所选帖子必须存在于生成列表中。此处无法显示帖子正文。',
    }),
    seedTransfer: {
      label: '将一条生成的 Twitter 初始帖子复制到 Reddit',
      help: 'Twitter 运行结束后，复制所选帖子一次。角色和内容保持一致，原有初始帖子也会保留。所选帖子必须存在于生成列表中。',
      ordinal: '生成的 Twitter 初始帖子编号（从 1 开始）',
      error: '请输入大于 0 的整数作为帖子编号。',
      delay: '延迟（Reddit 轮数）', delayHelp: '输入 0 可随初始帖子一同转移。延迟 N 轮时，将在第 N + 1 轮决策前转移。',
      delayError: '请输入 0 至 23 之间且小于最大轮数的整数。',
    },
    redditCheckpoint: {
      label: '准备 Reddit 检查点',
      help: '仅使用 Reddit，运行一轮。请选择 2–8 个角色。捕获时发布初始帖子，继续运行时添加评论。',
      poster: '初始帖子角色索引（从 0 开始）',
      post: '初始帖子内容',
      comment: '继续运行时的评论',
      maximumError: '请输入 2 至 8 的角色数量上限。',
      posterError: '请输入小于角色数量上限的索引。',
      textError: '请输入 1–512 个 UTF-8 字节的文本，且不含控制字符。',
    },
    suggest: '建议平台', suggested: '已选中建议的平台。您可以在审阅前修改设置。', suggestionUnclear: '平台选择保持原样。请选择要使用的平台。',
    configuration: {
      title: '已保存的情景配置',
      read: '读取已保存的配置',
      loaded: '已加载保存的配置。',
      effective: '生效的原生控制参数',
      proposals: '模型生成的建议',
      time: '时间与活动',
      topics: '热门话题',
      platformControls: '平台设置',
      total_simulation_hours: '模拟总时长（小时）',
      minutes_per_round: '每轮分钟数',
      agents_per_hour_min: '每小时最少代理数',
      agents_per_hour_max: '每小时最多代理数',
      peak: '高峰时段',
      off_peak: '非高峰时段',
      morning: '早晨时段',
      work: '工作时段',
      hours: '小时（0–23）',
      multiplier: '活动倍率',
      viral_threshold: '病毒式传播阈值',
      recency_weight: '时效性权重',
      popularity_weight: '热度权重',
      relevance_weight: '相关性权重',
      echo_chamber_strength: '回音室强度',
      unavailable: '没有可用的已保存建议。',
      none: '无',
      omitted: '另有 {count} 个话题未显示。',
    },
    profiles: { title: '已保存的角色档案', actor: '角色', choose: '选择角色', read: '读取已保存的档案',
      loaded: '已加载保存的档案。', handle: '帐号', description: '描述', persona: '人设', support: '保留的证据' },
    additionalSources: '其他保留文档', noAdditionalSources: '加载来源库以选择此项目的其他文档。', frozenSources: '此准备任务冻结的文档', sourcesHint: '已查看的来源固定在首位。请明确选择其他文档，顺序以来源库为准。每份文档的证据须关联已选角色或其关系。完整来源集须符合现有文本及情景上下文限制，超限将被拒绝。',
    reservation: '显示的上限是在共享支出限制内预留的额度，并非实际账单费用。启动会在可信操作员授权下明确请求准备。',
    title: '模拟准备', intro: '先审阅绑定来源的新计划，再明确启动丰富角色和情景输入的生成。', source: '保留的来源', selectSource: '请先在来源库查看属于此项目的保留来源。', types: '角色类型（不选表示全部）', maximum: '角色数量上限', seed: '原生随机种子', platforms: '平台', rounds: '轮数上限', requirement: '模拟要求', review: '审阅准备计划', start: '启动准备', refresh: '刷新持久状态', reset: '清空准备视图', actors: '已选角色', project: '项目', revision: '项目修订版本', operation: '操作', projection: '冻结图投影 SHA-256', digest: '计划 SHA-256', ceiling: '保守预留上限（微美元）', disabled: '启动已禁用：需要可信模型授权及明确的预留上限。', assumptions: '丰富角色和情景细节是模型假设；来源引用是证据。角色按 UUID 排序选取前面的合格节点；种子不会随机抽取角色，也不保证模型输出可重复。', snapshot: '这是独立于合成群体预览的新冻结计划。图扫描并非原子快照。', disconnected: '关闭或断开此视图不会取消持久准备任务。', ready: '完整原生输入已发布。尚未执行模拟，也未生成报告。', changed: '输入已更改。启动前请审阅新计划。之前启动的操作仍可手动刷新。', lost: '未确认启动回复。请刷新同一操作，不要重复启动。', pending: '请求进行中…', files: '已发布工件清单', bytes: '字节', artifact: '工件 SHA-256', simulation: '已准备的模拟标识', progress: '进度', recovered: '之前启动操作的状态', states: { planned: '计划已审阅', queued: '已排队', preparing: '正在准备输入', ready: '输入已就绪', failed: '准备失败', cancelled: '准备已取消', uncertain: '结果不确定' }, stages: { planned: '已审阅', queued: '已排队', reading: '读取冻结来源', generating_profiles: '生成丰富角色', generating_config: '生成情景', publishing: '发布不可变输入', ready: '已发布', failed: '失败', cancelled: '已取消', uncertain: '不确定' },
    errors: { invalid_request: '请检查来源和准备选项。', not_found: '未找到属于此项目的操作或来源。', unauthorized: '授权已过期，请重新连接。', origin_denied: '受保护连接被拒绝。', conflict: '计划或项目版本已更改，或已尝试启动。', busy: '准备服务正忙。', tombstoned: '此来源绑定已不可用。', empty_selection: '没有符合所选类型的角色。', result_too_large: '准备结果超出限制。', preparation_unavailable: '此主机的可信准备服务不可用。', model_calls_disabled: '可信模型调用已禁用。', budget_denied: '共享支出上限拒绝了预留。', preparation_failed: '准备失败，没有已授权的就绪发布。', preparation_cancelled: '持久准备任务已取消。', preparation_uncertain: '结果不确定，请刷新，不要重新启动。', timeout: '请求超时，请刷新已启动操作。', transport_failure: '回复丢失，请刷新已启动操作。', invalid_reply: '回复不符合完整准备协议。', internal_error: '准备服务无法完成此请求。' }
  },
  ms: {
    restore: {
      title: 'Buka semula penyediaan yang dipulihkan', label: 'Resit pemulihan',
      hint: 'Tampalkan JSON daripada pemulihan yang berjaya dengan serahan Workbench atau objek result di dalamnya.',
      inspect: 'Periksa PDF yang dipulihkan dalam Pustaka Sumber dahulu.',
      pending: 'Sedang membaca resit pemulihan…', provenance: 'Asal pemulihan SHA-256', opened: 'Input yang dipulihkan hanya boleh dibaca. Pelancaran dilumpuhkan.',
      invalid: 'Gunakan output pemulihan yang mengandungi serahan Workbench. Tetapkan workbench_handoff kepada true dalam permintaan pemulihan.',
      sourceMismatch: 'Periksa PDF untuk serahan ini dalam Pustaka Sumber, kemudian tampalkan semula resit.',
      failed: 'Resit tidak dapat disahkan. Semak sumber yang diperiksa dan tampalkan semula output pemulihannya.',
    },
    pairedCheckpoint: {
      label: 'Pusingan terakhir untuk menyimpan titik semak berpasangan', range: last => last === 1 ? '(pusingan 1)' : `(pusingan 1–${last})`,
      default: 'Gunakan nilai lalai (pusingan 1 jika layak)',
      help: 'Untuk memilih pusingan, tetapkan had pelaku kepada 2–8 dan tempoh larian kepada 2–24 pusingan. Titik semak memerlukan 2–8 pelaku yang disediakan dan masa simulasi yang mencukupi. Perkongsian langsung disokong. Pemindahan siaran awal dan kawalan pelaksanaan memerlukan larian biasa. Pilih nilai lalai untuk mengubah pemindahan siaran awal.',
      error: 'Pilih pusingan sebelum pusingan akhir dengan had 2–8 pelaku atau kembali kepada nilai lalai.',
      preview: (cut, rounds, actors) => `Titik semak berpasangan · ${actors} pelaku · Kedua-dua platform berhenti bersama selewat-lewatnya pada akhir pusingan ${cut} daripada ${rounds}. ${cut > 1 ? 'Anda boleh meminta hentian selamat lebih awal. ' : ''}Larian biasa mengekalkan had pusingan asal.`,
      unavailable: 'Tetapan atau senarai pelaku ini tidak menyokong titik semak berpasangan. Anda masih boleh menyemak larian biasa.',
      twitter: 'Titik semak Twitter memerlukan tepat dua pelaku yang disediakan, pelan satu pusingan dan masa untuk satu langkah lagi.',
    },
    live: liveCopy({
      label: 'Tetapkan perkongsian langsung antara platform', title: 'Peraturan perkongsian langsung',
      help: 'Kongsi aktiviti baharu dalam larian berpasangan. Pemindahan dijadualkan selepas kedua-dua platform selesai setiap pusingan. Tiada panggilan model tambahan.',
      enabled: 'Terbitkan aktiviti yang sepadan sebagai siaran baharu', off: 'Penghantaran dimatikan. Peraturan dikekalkan tanpa berkongsi siaran.',
      direction: 'Arah', both: 'Dua hala', events: 'Aktiviti untuk dikongsi',
      kinds: { CREATE_POST: 'Siaran', CREATE_COMMENT: 'Komen', QUOTE_POST: 'Petikan', REPOST: 'Siaran semula' },
      transform: 'Format siaran di destinasi',
      formats: { verbatim: 'Teks asal', quote: 'Petikan dengan sumber', summary: 'Ayat pertama', paraphrase: 'Parafrasa berasaskan peraturan', commentary: 'Ulasan simulasi' },
      actors: 'ID pelaku sumber', all: n => `Semua pelaku (${n})`,
      actorHelp: 'Biarkan kosong untuk semua pelaku atau masukkan ID bermula dari 0 dan pisahkan dengan koma. Semak nama dalam pelan sebelum bermula.',
      delay_rounds: 'Kelewatan dalam pusingan (1–23)', max_per_round: 'Had siaran setiap arah bagi setiap pusingan (1–8)', max_hops: 'Had lintasan setiap rantaian (1–8)',
      limits: 'Kelewatan satu pusingan menghantar aktiviti pusingan 1 sebelum keputusan pusingan 2. Salinan tidak dihantar balik secara automatik. Reaksi boleh merentas platform sehingga had rantaian.',
      delivery: 'Penghantaran terawal', earliest: n => `Sebelum keputusan pusingan ${n} jika ada aktiviti yang sepadan dalam pusingan 1`,
      errors: {
        events: 'Pilih sekurang-kurangnya satu jenis aktiviti.', actors: 'Gunakan nombor bulat unik bermula dari 0 dan kurang daripada had pelaku.',
        delay_rounds: 'Pilih sekurang-kurangnya dua pusingan dan masukkan nombor bulat dari 1 hingga 23 yang kurang daripada jumlah pusingan.',
        max_per_round: 'Masukkan nombor bulat dari 1 hingga 8.', max_hops: 'Masukkan nombor bulat dari 1 hingga 8.',
      },
    }),
    passageContext: {
      title: 'Teks sumber yang digunakan untuk penyediaan', whole: 'Dokumen penuh', selected: 'Petikan terpilih',
      count: (selected, limit) => `${selected} daripada ${limit} petikan dipilih`,
      position: (ordinal, count) => `Petikan ${ordinal} daripada ${count}`, page: 'Halaman', preview: 'Pratonton petikan',
      inspectAnchor: 'Periksa dokumen ini dalam pustaka sumber untuk menggunakan petikannya.',
      unloaded: 'Muatkan petikan tersimpan untuk dokumen ini.', load: 'Muatkan petikan',
      loading: 'Memuatkan petikan…', loaded: 'Petikan tersimpan telah dimuatkan.',
      empty: 'Dokumen ini tiada petikan tersimpan.', failed: 'Petikan gagal dimuatkan.', retry: 'Cuba muatkan petikan lagi',
      required: 'Pilih sekurang-kurangnya satu petikan daripada dokumen ini.',
    },
    bridge: bridgeCopy({
      label: 'Pilih tempat siaran awal dipaparkan',
      help: 'Platform asal menerima semua siaran asal. Hanya siaran terpilih di destinasi terjejas, walaupun pemindahan dimatikan. Gunakan larian baharu.',
      source: 'Asal → destinasi', distribution: 'Edaran awal',
      shared: 'Kedua-dua platform', sourceOnly: 'Platform asal sahaja',
      ordinal: 'Nombor siaran awal yang dijana (bermula pada 1)', post: n => `Siaran awal ${n}`,
      enabled: 'Pelaku yang sama menerbitkan satu salinan tambahan di destinasi',
      transform: 'Format pemindahan', verbatim: 'Teks asal', quote: 'Petikan dengan platform asal dan ID pelaku',
      delay: 'Kelewatan (pusingan destinasi)', delayHelp: 'Gunakan 0 untuk siaran awal. Kelewatan N pusingan menerbitkan siaran sebelum keputusan pada pusingan N + 1. Simulasi mesti mencapai pusingan itu.',
      immediate: 'Semasa edaran awal', before: n => `Sebelum keputusan destinasi pada pusingan ${n}`,
      off: 'Pemindahan dimatikan', noText: 'Siaran terpilih mesti ada dalam senarai yang dijana. Teksnya tidak tersedia di sini.',
    }),
    seedTransfer: {
      label: 'Salin satu siaran awal Twitter yang dijana ke Reddit',
      help: 'Siaran terpilih disalin sekali selepas Twitter selesai. Pelaku dan teks dikekalkan, dan siaran awal sedia ada dipelihara. Siaran terpilih mesti ada dalam senarai yang dijana.',
      ordinal: 'Nombor siaran awal Twitter yang dijana (bermula pada 1)',
      error: 'Masukkan nombor bulat positif untuk siaran awal.',
      delay: 'Kelewatan (pusingan Reddit)', delayHelp: 'Gunakan 0 untuk memindahkan siaran bersama siaran awal. Kelewatan N pusingan memindahkan siaran sebelum keputusan pada pusingan N + 1.',
      delayError: 'Masukkan nombor bulat dari 0 hingga 23 yang kurang daripada bilangan pusingan maksimum.',
    },
    redditCheckpoint: {
      label: 'Sediakan pusat pemeriksaan Reddit',
      help: 'Menggunakan Reddit sahaja untuk satu pusingan. Pilih 2–8 pelaku. Siaran awal disemai semasa tangkapan dan komen ditambah semasa sambungan.',
      poster: 'Indeks pelaku siaran awal (bermula pada 0)',
      post: 'Teks siaran awal',
      comment: 'Komen sambungan',
      maximumError: 'Masukkan had 2 hingga 8 pelaku.',
      posterError: 'Masukkan indeks yang lebih kecil daripada had pelaku.',
      textError: 'Masukkan 1–512 bait UTF-8 teks tanpa aksara kawalan.',
    },
    suggest: 'Cadangkan platform', suggested: 'Platform yang dicadangkan telah dipilih. Anda boleh mengubah tetapan sebelum menyemak.', suggestionUnclear: 'Pilihan platform kekal sama. Pilih platform yang ingin anda gunakan.',
    configuration: {
      title: 'Konfigurasi senario tersimpan',
      read: 'Baca konfigurasi tersimpan',
      loaded: 'Konfigurasi tersimpan telah dimuatkan.',
      effective: 'Kawalan asli yang berkuat kuasa',
      proposals: 'Cadangan yang dijana',
      time: 'Masa dan aktiviti',
      topics: 'Topik hangat',
      platformControls: 'Tetapan platform',
      total_simulation_hours: 'Jumlah jam simulasi',
      minutes_per_round: 'Minit setiap pusingan',
      agents_per_hour_min: 'Minimum ejen setiap jam',
      agents_per_hour_max: 'Maksimum ejen setiap jam',
      peak: 'Waktu puncak',
      off_peak: 'Luar waktu puncak',
      morning: 'Waktu pagi',
      work: 'Waktu kerja',
      hours: 'Jam (0–23)',
      multiplier: 'Pengganda aktiviti',
      viral_threshold: 'Ambang tular',
      recency_weight: 'Wajaran kekinian',
      popularity_weight: 'Wajaran populariti',
      relevance_weight: 'Wajaran kerelevanan',
      echo_chamber_strength: 'Kekuatan ruang gema',
      unavailable: 'Tiada cadangan tersimpan tersedia.',
      none: 'Tiada',
      omitted: 'Topik tambahan yang tidak dipaparkan ({count}).',
    },
    profiles: { title: 'Profil pelaku tersimpan', actor: 'Pelaku', choose: 'Pilih pelaku', read: 'Baca profil tersimpan',
      loaded: 'Profil tersimpan dimuatkan.', handle: 'Nama pengguna', description: 'Penerangan', persona: 'Persona', support: 'Bukti tersimpan' },
    additionalSources: 'Dokumen tersimpan tambahan', noAdditionalSources: 'Muatkan pustaka sumber untuk memilih dokumen lain daripada projek ini.', frozenSources: 'Dokumen dibekukan dalam penyediaan ini', sourcesHint: 'Sumber yang diperiksa kekal pertama. Pilih dokumen lain secara jelas; susunannya mengikut pustaka. Setiap dokumen mesti mempunyai bukti berkaitan pelaku dipilih atau hubungannya. Set lengkap mesti mematuhi had teks dan konteks senario sedia ada; set berlebihan ditolak.',
    reservation: 'Had yang dipaparkan menempah kapasiti di bawah had perbelanjaan bersama. Ini bukan kos yang dibilkan. Mula meminta penyediaan secara jelas di bawah kebenaran pengendali dipercayai.',
    title: 'Penyediaan simulasi', intro: 'Semak pelan baharu yang terikat pada sumber, kemudian jadualkan persona terperinci dan input senario secara jelas.', source: 'Sumber tersimpan', selectSource: 'Periksa sumber tersimpan milik projek dalam pustaka sumber dahulu.', types: 'Jenis pelaku (tiada pilihan bermaksud semua)', maximum: 'Had pelaku', seed: 'Benih asli', platforms: 'Platform', rounds: 'Had pusingan', requirement: 'Keperluan simulasi', review: 'Semak penyediaan', start: 'Mulakan penyediaan', refresh: 'Segarkan status tahan lama', reset: 'Kosongkan paparan penyediaan', actors: 'Pelaku dipilih', project: 'Projek', revision: 'Semakan projek', operation: 'Operasi', projection: 'SHA-256 unjuran beku', digest: 'SHA-256 pelan', ceiling: 'Had tempahan konservatif (mikro-USD)', disabled: 'Mula dinyahdayakan: kebenaran model dipercayai dan had tempahan konkrit diperlukan.', assumptions: 'Persona terperinci dan senario ialah andaian model. Rujukan sumber ialah bukti. Pelaku ialah nod layak pertama mengikut susunan UUID; benih tidak merawakkan pilihan pelaku atau menjamin output model yang sama.', snapshot: 'Ini semakan beku baharu, berasingan daripada pratonton populasi sintetik. Imbasan graf bukan petikan atomik.', disconnected: 'Menutup atau memutuskan paparan ini tidak membatalkan penyediaan tahan lama.', ready: 'Input asli lengkap diterbitkan. Tiada simulasi dilaksanakan dan tiada laporan dihasilkan.', changed: 'Input berubah. Semak pelan baharu sebelum Mula. Operasi terdahulu masih boleh disegarkan secara jelas.', lost: 'Balasan Mula belum disahkan. Segarkan operasi yang sama; jangan mulakan pendua.', pending: 'Permintaan sedang diproses…', files: 'Manifest artifak diterbitkan', bytes: 'bait', artifact: 'SHA-256 artifak', simulation: 'ID simulasi disediakan', progress: 'Kemajuan', recovered: 'Status operasi yang dimulakan sebelum ini', states: { planned: 'Pelan disemak', queued: 'Dalam baris gilir', preparing: 'Menyediakan input', ready: 'Input sedia', failed: 'Penyediaan gagal', cancelled: 'Penyediaan dibatalkan', uncertain: 'Hasil tidak pasti' }, stages: { planned: 'Disemak', queued: 'Dalam baris gilir', reading: 'Membaca sumber beku', generating_profiles: 'Menjana persona terperinci', generating_config: 'Menjana senario', publishing: 'Menerbitkan input kekal', ready: 'Diterbitkan', failed: 'Gagal', cancelled: 'Dibatalkan', uncertain: 'Tidak pasti' },
    errors: { invalid_request: 'Semak sumber dan pilihan penyediaan.', not_found: 'Operasi atau sumber milik projek tidak ditemui.', unauthorized: 'Kebenaran tamat. Sambung semula.', origin_denied: 'Sambungan terlindung ditolak.', conflict: 'Pelan atau semakan projek berubah, atau Mula sudah dicuba.', busy: 'Perkhidmatan penyediaan sibuk.', tombstoned: 'Ikatan sumber ini tidak lagi tersedia.', empty_selection: 'Tiada pelaku layak untuk jenis ini.', result_too_large: 'Hasil penyediaan melebihi had.', preparation_unavailable: 'Penyediaan dipercayai tidak tersedia pada hos ini.', model_calls_disabled: 'Panggilan model dipercayai dinyahdayakan.', budget_denied: 'Had perbelanjaan bersama menolak tempahan.', preparation_failed: 'Penyediaan gagal; tiada penerbitan sedia dibenarkan.', preparation_cancelled: 'Penyediaan tahan lama dibatalkan.', preparation_uncertain: 'Hasil tidak pasti. Segarkan; jangan mulakan semula.', timeout: 'Permintaan tamat masa. Segarkan operasi yang dimulakan.', transport_failure: 'Balasan hilang. Segarkan operasi yang dimulakan.', invalid_reply: 'Balasan tidak memenuhi kontrak penyediaan lengkap.', internal_error: 'Perkhidmatan penyediaan tidak dapat melengkapkan permintaan ini.' }
  }
}
export const preparationCopyFor = locale => preparationCopy[locale] || preparationCopy.en
export function preparationError(copy, code) {
  const normalized = ({ deadline: 'timeout', cancelled: 'timeout', disconnected: 'unauthorized', source_denied: 'unauthorized' })[code] || code
  return Object.hasOwn(copy.errors, normalized) ? copy.errors[normalized] : copy.errors.internal_error
}

const uncertainGoal = /[?？"'‘’“”「」『』`]|\b(?:no|not|never|cannot|without|except|avoid|exclude|skip|neither|nor|or|either|instead|rather|maybe|perhaps|if|whether|unless|tidak|jangan|tanpa|bukan|kecuali|elak(?:kan)?|atau|mungkin|jika)\b|[不別别無无]|禁止|避免|排除|或者|或是|是否/u
const chosenPlatforms = /(?:(both|kedua-dua|同时|同時)\s*)?\b(twitter|reddit)\b(?:\s*(?:and|&|dan|和|与|與|及|、)\s*\b(twitter|reddit)\b)?(?:\s+(?:only|sahaja))?$/u
const nonInstructionContext = /\b(?:examples?|samples?|hypothetical(?:ly)?|quot(?:e|es|ed|ing|ation|ations)|ignor(?:e|es|ed|ing)|(?:disregard|discard|reject)(?:s|ed|ing)?|vetoe?d|contoh|petikan|abaikan|tolak|ditolak)\b|例子|示例|範例|范例|举例|舉例|引用|忽略|忽視|忽视|拒绝|拒絕/u
const platformDirectives = [
  /^(?:please\s+)?(?:use|compare|platforms?\s*[:：])$/u,
  /^(?:please\s+)?(?:run|simulate|prepare|test|model)(?:\s+(?:it|(?:(?:a|the|this)\s+)?(?:simulation|scenario|experiment)))?\s+(?:on|across|using)$/u,
  /^(?:sila\s+)?(?:guna|gunakan|bandingkan|platform\s*[:：])$/u,
  /^(?:sila\s+)?(?:jalankan|simulasikan|uji)(?:\s+(?:simulasi|senario)(?:\s+ini)?)?\s+di$/u,
  /^(?:使用|比较|比較|平台\s*[:：])$/u,
]

export function suggestedPlatforms(goal) {
  const text = goal.trim().toLowerCase()
  // A heading or prior sentence can mark the final directive as illustrative
  // or rejected. Check the whole goal before taking a final clause.
  if (uncertainGoal.test(text) || nonInstructionContext.test(text)) return null
  // Other platform mentions also qualify the directive.
  const mentions = text.match(/\b(?:twitter|reddit)\b/gu) || []
  if (mentions.length < 1 || mentions.length > 2) return null
  const clause = text.split(/[.!;。！；\n]+/u).map(part => part.trim()).filter(Boolean).at(-1)
  const target = chosenPlatforms.exec(clause)
  if (!target) return null
  const [, both, first, second] = target
  if ((both && !second) || first === second || mentions.length !== (second ? 2 : 1)) return null
  const prefix = clause.slice(0, target.index).trim()
  if (!platformDirectives.some(directive => directive.test(prefix))) return null
  return new Set(second ? [first, second] : [first])
}
