// Local end-to-end test: import the actual reviewed Matter Hub #583 sender.
import { pathToFileURL } from "node:url";
const { LockAttribution } = await import(pathToFileURL(`${process.env.MATTERHUB_SOURCE}/packages/backend/src/services/home-assistant/lock-attribution.ts`).href);
const socket = new WebSocket(process.env.TEST_WS_URL!);
const requests = new Map<number, {resolve: (v: unknown) => void, reject: (e: unknown) => void}>();
let nextId = 0;
let pendingReports = 0;
let readyResolve: () => void;
const ready = new Promise<void>((resolve) => { readyResolve = resolve; });
socket.addEventListener("message", ({data}) => {
  const message = JSON.parse(String(data));
  if (message.type === "auth_required") socket.send(JSON.stringify({type:"auth",access_token:process.env.TEST_ACCESS_TOKEN}));
  else if (message.type === "auth_ok") readyResolve();
  else if (message.type === "result") {
    if (message.result?.accepted === false && message.result?.pending === true) pendingReports++;
    const request = requests.get(message.id);
    requests.delete(message.id);
    if (message.success) request?.resolve(message.result);
    else request?.reject(new Error(message.error?.code ?? "ha_error"));
  }
});
const connection = {sendMessagePromise(message: unknown) {
  const id = ++nextId;
  return new Promise((resolve, reject) => {requests.set(id,{resolve,reject});socket.send(JSON.stringify({...message as object,id}));});
}};
try {
  await ready;
  const result: any = await connection.sendMessagePromise({type:"call_service",domain:"lock",service:"unlock",target:{entity_id:process.env.TEST_LOCK},service_data:{}});
  const client = {connection,haRunning:true,runningSince:1,messageTimeoutMs:5000};
  const sender = new LockAttribution(client, () => {});
  const accepted = await sender.report(process.env.TEST_LOCK!,"lock.unlock",result.context.id,"Google");
  process.stdout.write(JSON.stringify({accepted,context_id:result.context.id,pending_reports:pendingReports}));
} finally {socket.close();}
