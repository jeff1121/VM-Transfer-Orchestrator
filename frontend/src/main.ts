import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import { router } from './router'
import { i18n } from './i18n'

const app = createApp(App)
app.use(createPinia())
app.use(i18n)
app.use(router)
app.mount('#app')

async function registerServiceWorker() {
  const { Workbox } = await import('workbox-window')
  const worker = new Workbox('/sw.js', { scope: '/', type: 'classic' })
  worker.addEventListener('installed', event => {
    if (!event.isUpdate) window.dispatchEvent(new CustomEvent('vmto-offline-ready'))
  })
  worker.addEventListener('activated', event => {
    if (event.isUpdate || event.isExternal) window.location.reload()
  })
  await worker.register({ immediate: true })
}

if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  registerServiceWorker().catch(error => console.warn('無法啟用離線功能', error))
}
