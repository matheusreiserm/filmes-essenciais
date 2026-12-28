// Grava no Firestore (documento acesso/chave) a chave que abre o catálogo publicado, com o login
// do Firebase CLI (o mesmo do `firebase deploy`). O gerar_catalogo.py chama este script quando cria
// uma chave nova; a chave vem do .env (CHAVE_SITE) e não aparece na saída.
//
//     npx --yes -p firebase-tools@16.0.1 node gravar_chave_firestore.js filmes-essenciais
"use strict";
const fs = require("fs");
const path = require("path");

// O npx põe o node_modules/.bin do firebase-tools no PATH; a biblioteca fica ao lado
function libFirebaseTools() {
  for (const dir of (process.env.PATH || "").split(path.delimiter)) {
    if (!/node_modules[\\/]\.bin[\\/]?$/.test(dir)) continue;
    const lib = path.join(dir, "..", "firebase-tools", "lib");
    if (fs.existsSync(path.join(lib, "apiv2.js"))) return lib;
  }
  throw new Error("firebase-tools não encontrado: rode pelo `npx -p firebase-tools@16.0.1 node ...`.");
}

function lerChave() {
  const env = fs.readFileSync(path.join(__dirname, ".env"), "utf8").replace(/^﻿/, "");
  const m = /^\s*CHAVE_SITE\s*=\s*["']?([A-Za-z0-9+/=_-]+)["']?\s*$/m.exec(env);
  if (!m) throw new Error("CHAVE_SITE não está no .env.");
  return m[1];
}

async function main() {
  const projeto = process.argv[2];
  if (!projeto) throw new Error("Falta o ID do projeto Firebase.");
  const lib = libFirebaseTools();
  const auth = require(path.join(lib, "auth"));
  const { requireAuth } = require(path.join(lib, "requireAuth"));
  const apiv2 = require(path.join(lib, "apiv2"));
  const { firestoreOrigin } = require(path.join(lib, "api"));

  const options = {};
  const conta = auth.selectAccount(undefined, __dirname);
  if (!conta) throw new Error("O Firebase CLI está sem login (npx firebase-tools login).");
  auth.setActiveAccount(options, conta);
  await requireAuth(options);
  apiv2.setDefaultQuotaProject(projeto);

  const client = new apiv2.Client({ urlPrefix: firestoreOrigin(), auth: true, apiVersion: "v1" });
  await client.patch(`projects/${projeto}/databases/(default)/documents/acesso/chave`, {
    fields: { k: { stringValue: lerChave() } },
  });
  console.log(`Chave gravada no Firestore de ${projeto} (acesso/chave).`);
}

main().catch((e) => {
  console.error(e && e.message ? e.message : e);
  process.exit(1);
});
