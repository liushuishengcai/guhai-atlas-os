// 测试用浏览器：新版用本机 Edge；Chromium 81 用 var/tools/chromium-81（npmmirror 的 r737027 = 81.0.4044.0）。
import { fileURLToPath } from 'node:url'
export const EDGE = process.env.ATLAS_EDGE || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
export const CHROMIUM81 = process.env.ATLAS_CHROMIUM81 ||
  fileURLToPath(new URL('../../var/tools/chromium-81/chrome-win/chrome.exe', import.meta.url))
