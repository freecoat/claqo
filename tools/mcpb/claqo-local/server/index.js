#!/usr/bin/env node
// Claqo — estensione locale per Claude Desktop / Cowork (α.172.334).
// Ponte stdio ↔ HTTP: ogni messaggio JSON-RPC ricevuto da Claude su stdin
// viene inoltrato a CLAQO_URL/mcp con il token personale; la risposta torna
// su stdout. Nessuna dipendenza: richiede Node 18+ (fetch integrato), che
// Claude Desktop fornisce. I log vanno su stderr (stdout è riservato al protocollo).
'use strict';

const BASE = (process.env.CLAQO_URL || 'http://localhost:8000').replace(/\/+$/, '');
const TOKEN = process.env.CLAQO_TOKEN || '';
const ENDPOINT = BASE + '/mcp';

function log(...a) { process.stderr.write('[claqo] ' + a.join(' ') + '\n'); }
function send(obj) { process.stdout.write(JSON.stringify(obj) + '\n'); }

function errorFor(msg, code, message) {
  if (!msg || msg.id === undefined || msg.id === null) return; // notifica: niente risposta
  send({ jsonrpc: '2.0', id: msg.id, error: { code, message } });
}

async function forward(msg) {
  let res;
  try {
    res = await fetch(ENDPOINT, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream',
        'Authorization': 'Bearer ' + TOKEN,
      },
      body: JSON.stringify(msg),
    });
  } catch (e) {
    log('Claqo non raggiungibile:', ENDPOINT, String(e && e.message || e));
    return errorFor(msg, -32000, 'Claqo non raggiungibile su ' + BASE + ': è acceso e l\'indirizzo è giusto?');
  }
  if (res.status === 202) return;
  if (res.status === 401) {
    return errorFor(msg, -32001, 'Token Claqo non valido o scaduto: creane uno nuovo in Impostazioni → Connettore Claude.');
  }
  let body;
  try { body = await res.json(); } catch (e) {
    return errorFor(msg, -32002, 'Risposta non valida da Claqo (HTTP ' + res.status + ')');
  }
  if (Array.isArray(body)) body.forEach(send); else send(body);
}

if (!TOKEN.startsWith('mcp_')) log('attenzione: token mancante o non valido (deve iniziare con mcp_)');
log('pronto, inoltro a', ENDPOINT);

let buf = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => {
  buf += chunk;
  let i;
  while ((i = buf.indexOf('\n')) >= 0) {
    const line = buf.slice(0, i).trim();
    buf = buf.slice(i + 1);
    if (!line) continue;
    let msg;
    try { msg = JSON.parse(line); } catch (e) {
      send({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'JSON non valido' } });
      continue;
    }
    forward(msg).catch((e) => { log('errore:', e && e.stack || e); errorFor(msg, -32603, 'Errore interno estensione'); });
  }
});
process.stdin.on('end', () => process.exit(0));
