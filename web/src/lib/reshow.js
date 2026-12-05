// 页签里藏着的页面切回来时要不要重取数据（2026-11-30 用户定）：打开过的页面切走时不卸载（app.jsx Pane），
// 期间在别的页面买了指标、装了插件、订阅了策略，切回来要看到新的。页面把 useReshow() 的返回值放进取数 useEffect 的依赖里：
// 藏着的这段时间有成功的写操作（authApi 的 POST/PUT/DELETE），切回来时数字加一、重取一次；界面状态（选的页签、滚动、打开的抽屉）不变。
import { useContext, useEffect, useRef, useState } from 'preact/hooks'
import { PaneOn } from '../ui/index.jsx'
import { writeSeq } from './auth.js'

export function useReshow() {
  const on = useContext(PaneOn)
  const [n, setN] = useState(0)
  const at = useRef(writeSeq())
  useEffect(() => {
    if (!on) { at.current = writeSeq(); return }
    if (writeSeq() !== at.current) { at.current = writeSeq(); setN((x) => x + 1) }
  }, [on])
  return n
}
