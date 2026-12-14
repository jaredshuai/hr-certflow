// 公共反馈小组件的运行时配置占位文件。
//
// 默认空对象 = 小组件静默关闭：入口只在 window.__FEEDBACK_CONFIG__.feedbackWidgetUrl
// 通过安全校验（以单个 `/` 开头的站内相对路径，或 http/https 绝对地址）时才插入
// script；未启用时零 DOM 改动、零网络请求、零排障缓冲。
// 本仓库是 GitHub 公仓，绝不写入任何真实集群地址、内网地址或业务标识。
// 部署侧启用时用 ConfigMap 以 subPath 覆盖本文件注入配置，例如：
//
//   window.__FEEDBACK_CONFIG__ = {
//     feedbackWidgetUrl: '<由部署侧私有 values 注入的脚本地址>',
//     feedbackAppId: '<由部署侧私有 values 注入的应用标识>',
//   };
//
// nginx 对本文件返回 Cache-Control: no-store，覆盖挂载后浏览器不会死缓存旧配置。
window.__FEEDBACK_CONFIG__ = window.__FEEDBACK_CONFIG__ || {};
