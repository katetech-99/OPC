import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { StitchProxy } from "@google/stitch-sdk";
import { ProxyAgent, setGlobalDispatcher } from "undici";


function envValue(name) {
  const value = process.env[name];
  return value && value.trim() ? value : undefined;
}

const config = {};
const apiKey = envValue("STITCH_API_KEY");
const accessToken = envValue("STITCH_ACCESS_TOKEN");
const projectId = envValue("GOOGLE_CLOUD_PROJECT");
const baseUrl =
  envValue("STITCH_HOST") ??
  envValue("STITCH_API_URL") ??
  envValue("STITCH_API_ENDPOINT");
const timeout = envValue("STITCH_TIMEOUT_MS");
const proxyUrl =
  envValue("HTTPS_PROXY") ??
  envValue("https_proxy") ??
  envValue("HTTP_PROXY") ??
  envValue("http_proxy");

if (proxyUrl) {
  setGlobalDispatcher(new ProxyAgent(proxyUrl));
}

if (apiKey) {
  config.apiKey = apiKey;
}
if (accessToken) {
  config.accessToken = accessToken;
}
if (projectId) {
  config.projectId = projectId;
}
if (baseUrl) {
  config.baseUrl = baseUrl;
}
if (timeout) {
  config.timeout = Number(timeout);
}

const proxy = new StitchProxy(config);
const transport = new StdioServerTransport();

try {
  await proxy.start(transport);
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error));
  process.exit(1);
}
