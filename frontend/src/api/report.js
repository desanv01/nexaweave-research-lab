import service from './index'

/**
 * The server resolves ordinary opens against the current run across tabs.
 * Only a reviewed replacement carries a predecessor and a new operation ID.
 */
export const generateReport = (data) => service.post('/api/report/generate', data)

export const currentRunReport = (identity) =>
  service.post('/api/report/generate/status', { ...identity, lookup_only: true })

/**
 * 获取报告生成状态
 * @param {string} reportId
 */
export const getReportStatus = (reportId) => {
  return service.post('/api/report/generate/status', { report_id: reportId })
}

/**
 * 获取 Agent 日志（增量）
 * @param {string} reportId
 * @param {number} fromLine - 从第几行开始获取
 */
export const getAgentLog = (reportId, fromLine = 0) => {
  return service.get(`/api/report/${reportId}/agent-log`, { params: { from_line: fromLine } })
}

/**
 * 获取控制台日志（增量）
 * @param {string} reportId
 * @param {number} fromLine - 从第几行开始获取
 */
export const getConsoleLog = (reportId, fromLine = 0) => {
  return service.get(`/api/report/${reportId}/console-log`, { params: { from_line: fromLine } })
}

/**
 * 获取报告详情
 * @param {string} reportId
 */
export const getReport = (reportId, includeChat = false) => {
  return service.get(`/api/report/${reportId}`, includeChat ? { params: { include_chat: true } } : {})
}

/**
 * 与 Report Agent 对话
 * @param {Object} data - { simulation_id, message, chat_history? }
 */
export const chatWithReport = (data) => {
  return service.post('/api/report/chat', data)
}
