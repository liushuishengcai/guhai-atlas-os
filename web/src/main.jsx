import { render } from 'preact'
import './styles/tokens.css'
import './styles/ui.css'
import './styles/shell.css'
import './styles/fix-trade.css'
import './styles/fix-create.css'
import './styles/kline.css'
import './styles/os-plugins.css'
import { installTokenFetch } from './lib/api.js'
import { App } from './app.jsx'
import { applyPrefs, loadPrefs, trackKeyboardFocus } from './lib/prefs.js'
import { setupPwa } from './pwa.js'
import { startMobileCards } from './lib/mcard.js'

installTokenFetch()            // 所有 /api/ 请求带本机令牌或设备令牌（lib/api.js）
applyPrefs(loadPrefs())
trackKeyboardFocus()
window.__ATLAS_BUILD = __BUILD__
render(<App />, document.getElementById('app'))
setupPwa()
startMobileCards()
