// 调用时绑定本行会话，避免异步请求拦截器改用另一标签页刚写入的身份。
export const receiptWriteConfig = () => ({
  headers: { Authorization: `Bearer ${localStorage.getItem("token") ?? ""}` },
});
