// craco.config.js - 修复 Node.js v20 兼容性问题
module.exports = {
  // CRA may generate an empty allowed host when a proxy is configured but no
  // LAN URL is available. Override it after CRA has built the full config.
  devServer: (config) => ({
    ...config,
    allowedHosts: ['localhost'],
    port: 3000,
  }),
};
