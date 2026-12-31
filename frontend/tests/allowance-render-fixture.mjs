// The isolated render fixtures inject their own plan/dispatch methods and
// have no project transport. Exercise the real provider in project-allowance.
import { provide } from 'vue'
import { allowanceGate } from '../src/components/workbench/AllowanceReview.js'
export { default } from '../src/components/workbench/AllowanceReview.js'
export function mockSpendingGate() {
  return { ready: { value: true }, verify: async () => true, refresh() {} }
}
export function provideAllowance() {
  provide(allowanceGate, mockSpendingGate)
  return { notice: { value: '' }, bind() {}, clear() {}, refresh() {} }
}
