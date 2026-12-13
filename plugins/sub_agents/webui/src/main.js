import { createApp } from 'vue'
import App from './App.vue'
import './style.css'

// i18n setup
const _i18n = (typeof window !== 'undefined' && window.CHIYUKI_I18N) || {};
function $t(key, fallback) {
    return _i18n[key] || fallback || key;
}

const app = createApp(App)
app.config.globalProperties.$t = $t
app.mount('#app')
