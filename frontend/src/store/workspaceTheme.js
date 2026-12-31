import { ref } from 'vue'

// Keep the historical preference key. It contains only a presentation choice.
const key = 'nexaweave.operations.appearance'
export const themes = ['system', 'light', 'dark']
export const theme = ref('system')
try {
  const saved = localStorage.getItem(key)
  if (themes.includes(saved)) theme.value = saved
} catch { /* Storage is optional. */ }

export function saveTheme() {
  try { localStorage.setItem(key, theme.value) } catch { /* Keep the in-memory choice. */ }
}
