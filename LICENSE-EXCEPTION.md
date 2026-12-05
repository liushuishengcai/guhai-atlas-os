# 插件例外条款（Plugin Exception）

> 本例外条款依据 GNU AGPL-3.0 第 7 条作为「附加许可」（Additional Permission）随 [LICENSE](LICENSE) 一同发布。

## 中文说明（仅供参考，以英文条款为准）

股海星图开源版（下称「本程序」）整体按 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布。在此之外，著作权人给出以下附加许可：

1. **插件**：只通过本程序公开的插件接口与本程序交互的独立程序（下称「插件」），不因此被视为本程序的衍生作品。插件可以采用任何许可证发布，包括不公开源代码的许可证。「公开的插件接口」指：
   - Python：`atlas_core.plugin`、`atlas_sdk` 中公开的类、函数和数据结构，以及插件清单（manifest）规定的入口；
   - 前端：本程序向插件前端文件提供的扩展点和接口（图层、列、卡片、页面的 `ctx` 对象和组件库）；
   - 网络：本程序的 `/api/v1` HTTP 接口。
2. **远程插件的前端文件**：股海星图市场里的远程插件，其前端显示文件在本程序的界面里加载运行，适用第 1 条。
3. 本例外**不适用于**本程序本身：修改本程序（包括把本程序的代码复制进插件）并分发或通过网络提供服务，仍须遵守 AGPL-3.0。
4. 你修改本程序时，可以在你的修改版里删除本例外；保留时须原样保留。

---

## Plugin Exception

Additional permission under GNU AGPL version 3 section 7

As a special exception, the copyright holders of Guhai Atlas OS ("the Program") give you permission to
combine the Program with independent modules ("Plugins") that communicate with the Program solely through
the Program's published plugin interfaces, and to distribute and convey such Plugins under terms of your
choice, regardless of the license terms of the Program, provided that the Plugins do not include any part
of the Program's source code beyond what is necessary to call those interfaces.

"Published plugin interfaces" means: (a) the public classes, functions and data structures of the Python
packages `atlas_core.plugin` and `atlas_sdk`, and the entry points defined by the plugin manifest format;
(b) the extension points and the `ctx` objects and UI component library that the Program exposes to plugin
front-end files; and (c) the Program's `/api/v1` HTTP interface.

This exception does not apply to the Program itself: if you modify the Program and convey it or make it
available over a network, you must comply with the GNU AGPL version 3 for the Program.

If you modify the Program, you may extend this exception to your version, but you are not obligated to do
so. If you do not wish to do so, delete this exception statement from your version.
