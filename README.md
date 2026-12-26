# t3-muse-bridge

Ponte local entre o Muse e o T3 Code no macOS: status, aprovações, perguntas e notificações por evento.

*A local bridge between Muse and T3 Code on macOS: status, approvals, questions and event-driven notifications.*

![160 testes passando](https://img.shields.io/badge/testes-160%20passando-brightgreen)
![Python: só stdlib](https://img.shields.io/badge/python%203.9%2B-s%C3%B3%20stdlib-blue)
[![Licença: MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-green)](LICENSE)

**[Português](#português)** · **[English](#english)**

---

## Português

### Por que existe

Quem coordena agentes no T3 Code a partir de um assistente costuma perguntar de tempos em
tempos se já acabou. Esta ponte troca isso por eventos: ela assina o fluxo do próprio T3 Code
e avisa na hora em que uma thread conclui, falha, é cancelada, faz uma pergunta ou espera
aprovação. A resposta também pode vir de longe: o assistente deixa um pedido na mailbox, e a
ponte entrega ao T3 Code uma aprovação de uso único.

### Recursos

- Avisos de conclusão, falha, cancelamento, pergunta e aprovação, sem polling do T3 Code.
- Resposta a aprovações e perguntas pendentes, uma de cada vez.
- Visão geral das threads, lida do banco local em modo só leitura.
- Início de threads e envio de mensagens pela CLI do T3 Code, como contingência.
- Fila durável: um reinício não perde avisos, e o que terminou durante uma desconexão é
  recuperado.
- Só a biblioteca padrão do Python e ferramentas do macOS. Nada é baixado.

### Arquitetura

```
assistente --arquivo--> inbox/ --> bridge.py --> hellt3r.py --> banco do T3 (só leitura)
                                      |    \---> hellt3a.py --> WebSocket local do T3
assistente <--arquivo-- outbox/ <-----+     \--> hellt3w.py --> CLI t3
                                      |
                                      +-- notify.py <-- eventos do T3 (WebSocket local)
                                              \--> log | comando local --> seu webhook
```

| Componente | Papel |
| --- | --- |
| `bridge/bridge.py` | daemon; lê pedidos em `inbox/`, valida contra uma allowlist, executa e responde em `outbox/` |
| `tools/hellt3r.py` | status das threads, só leitura |
| `tools/hellt3a.py` | lista e responde aprovações e perguntas; emite e renova o token, guardado em arquivo 0600 |
| `tools/hellt3w.py` | contingência pela CLI `t3`: `start`, `send`, `show`, `list`, `add-project` |
| `bridge/notify.py` | transforma eventos em avisos, com fila em SQLite |
| `tools/notify-webhook.sh` | sender opcional: envia cada aviso por HTTPS ao endereço que você configurar |
| `bridge/restart-bridge.sh` | reinicia a ponte quando surge um arquivo em `restart-trigger/` |
| `installer/install.py` | instala, confere e remove tudo |

As decisões de projeto estão em [DESIGN.md](DESIGN.md).

### Requisitos

- macOS.
- T3 Code instalado e aberto, com a CLI em `~/.t3/bin/t3`.
- Python 3.9 ou mais novo em `/usr/bin/python3` (vem com as Command Line Tools da Apple).
- Um assistente capaz de ler e gravar arquivos neste Mac.

### Instalação

```sh
git clone https://github.com/Heldinhow/t3-muse-bridge.git
cd t3-muse-bridge

# 1. copia os arquivos, carrega dois LaunchAgents e testa a ponte
/usr/bin/python3 installer/install.py install

# 2. emite o token do T3 Code (90 dias; o valor nunca é mostrado)
/usr/bin/python3 ~/.hell-t3-bridge/tools/hellt3a.py issue-token

# 3. confere tudo
/usr/bin/python3 installer/install.py status
```

Não use `sudo`. Os nomes instalados são os originais do projeto:

| Local | Conteúdo |
| --- | --- |
| `~/.hell-t3-bridge/` | código, tokens, `notify.json` e fila de avisos |
| `~/hell-t3-bridge-data/` | `inbox/`, `outbox/`, `done/`, `restart-trigger/` e logs |
| `com.hell.t3bridge`, `com.hell.t3bridge-restarter` | LaunchAgents |

Para remover: `/usr/bin/python3 installer/install.py uninstall`. Dados, configuração e token
ficam, e o comando mostra como revogar o token.

### Uso básico

Grave o pedido com outro nome e renomeie, para a ponte nunca ler um arquivo pela metade:

```sh
cd ~/hell-t3-bridge-data
echo '{"argv": ["python3", "hellt3a.py", "pending"]}' > inbox/pedido-1.tmp
mv inbox/pedido-1.tmp inbox/pedido-1.json
sleep 5; cat outbox/pedido-1.json
```

Cada id (o nome do arquivo) só pode ser usado uma vez. Outros valores de `argv`:

| `argv` | Efeito |
| --- | --- |
| `["bridge-ping"]` | confere se a ponte está viva |
| `["python3", "hellt3r.py", "status"]` | visão geral das threads |
| `["python3", "hellt3a.py", "answer", "<id>", "approve", "--user-approved"]` | aprova um pedido, uma vez (`deny` recusa) |
| `["python3", "hellt3a.py", "answer", "<id>", "<texto>"]` | responde a uma pergunta |
| `["python3", "hellt3w.py", "send", "<thread>", "<mensagem>"]` | envia uma mensagem a uma thread |

As ferramentas também rodam direto no terminal, por exemplo
`/usr/bin/python3 ~/.hell-t3-bridge/tools/hellt3r.py status`.

Antes de o token vencer: `/usr/bin/python3 ~/.hell-t3-bridge/tools/hellt3a.py renew`.

### Notificações

A instalação começa em modo log: os avisos vão só para `~/hell-t3-bridge-data/bridge.log`.
Para recebê-los em outro lugar, você precisa de um endpoint HTTPS que siga este contrato.

**Requisição:** `POST` com `Content-Type: application/json` e `Authorization: Bearer <token>`:

```json
{
  "type": "event",
  "text": "[T3] \"Build\" concluído.",
  "event": "run",
  "state": "completed",
  "title": "Build"
}
```

| Campo | Valores |
| --- | --- |
| `type` | sempre `event` |
| `text` | mensagem pronta para exibir, em português |
| `event` | `run` (a thread terminou) ou `request` (alguém precisa responder) |
| `state` | em `run`: `completed`, `failed`, `cancelled`; em `request`: `question`, `approval` |
| `title` | título da thread, em até 80 caracteres, ou `null` |

**Resposta:** só o status 200 conta como entregue. Redirecionamentos não são seguidos.

**Falhas:** os avisos ficam numa fila durável e saem em ordem. Depois de uma falha há nova
tentativa a cada 30 s, e os seguintes esperam. Avisos com mais de 24 h são descartados.

Para configurar, copie o token para a área de transferência e grave-o num arquivo 0600:

```sh
(umask 077; pbpaste > ~/.hell-t3-bridge/notify-token.txt)
chmod 600 ~/.hell-t3-bridge/notify-token.txt
```

Edite `~/.hell-t3-bridge/notify.json`, com o caminho absoluto da sua pasta pessoal:

```json
{
  "sender": "command",
  "argv": ["/Users/SEU_USUARIO/.hell-t3-bridge/tools/notify-webhook.sh", "https://example.com/seu-endpoint"],
  "format": "json"
}
```

Reinicie com `touch ~/hell-t3-bridge-data/restart-trigger/agora`. Cada entrega aparece no log
como `delivered completed (exit 0, HTTP 200)`. Qualquer programa local que leia da entrada
padrão também serve de sender; sem `"format": "json"`, ele recebe só o texto.

### Modelo de segurança

- **Sem porta de rede.** O daemon só lê e grava arquivos, e a conexão com o T3 Code é local.
  A única saída da máquina é o sender que você configurar; ele recebe título e estado das
  threads. Não há telemetria.
- **Allowlist estrita.** Um pedido só escolhe entre os comandos previstos. Não escolhe
  programa, pasta nem variável de ambiente, e nada passa por um shell.
- **Aprovação de uso único.** `approve` libera só aquele pedido, nunca a sessão inteira, e
  exige `--user-approved`.
- **Tokens em arquivos 0600.** Não entram em argumentos de processo, resultados nem logs.
- **No máximo uma execução.** Um pedido interrompido não é repetido.

O limite mais importante: **quem grava em `inbox/` tem o poder da ponte.** `--user-approved`
registra que uma pessoa decidiu, mas não prova. Só dê acesso a essa pasta a um assistente que
peça a sua confirmação antes de aprovar. `outbox/` e `done/` guardam textos de pedidos e
mensagens e não expiram; limpe quando quiser.

### Limitações

- Só funciona no macOS.
- Depende do protocolo de orquestração 2 do T3 Code, uma interface interna testada na versão
  nightly `0.1.18-nightly.20261225.6800`. Uma atualização do T3 Code pode exigir ajustes.
- O token do T3 Code dura 90 dias e precisa ser renovado com `renew`.
- Um aviso pode chegar duas vezes se a confirmação do endpoint se perder.
- Um pedido com várias perguntas precisa ser respondido no app do T3 Code.
- Os textos dos avisos são só em português.

### Testes

```sh
tests/run.sh
```

São 160 testes, sem dependências; eles não usam o seu T3 Code nem a sua instalação. Os
resultados, inclusive com o T3 Code real, estão em [TEST-RESULTS.md](TEST-RESULTS.md).

### Como contribuir

1. Abra uma issue antes de uma mudança grande.
2. Mantenha só a biblioteca padrão e a compatibilidade com Python 3.9.
3. Inclua um teste para cada mudança de comportamento e rode `tests/run.sh`.
4. Não inclua tokens, endereços privados nem dados pessoais em código, testes ou logs.

Ao relatar um erro, informe as versões do macOS e do T3 Code e revise os logs antes de
colá-los: eles podem conter títulos de threads.

### Créditos

Inspirado no [t3-muse](https://github.com/mzkmnk-labs/t3-muse), do mzkmnk-labs. Partes do código
foram adaptadas dele sob a licença MIT. A lista do que veio de lá está em
[third_party/README.md](third_party/README.md), e a licença original, em
[third_party/t3-muse-LICENSE](third_party/t3-muse-LICENSE).

Projeto independente, sem vínculo com os responsáveis pelo Muse ou pelo T3 Code.

### Licença

[MIT](LICENSE).

---

## English

### Why it exists

Coordinating T3 Code agents from an assistant usually means asking every so often whether
they are done. This bridge replaces that with events: it subscribes to T3 Code's own stream
and tells you the moment a thread completes, fails, is cancelled, asks a question or waits
for approval. Answers can come from afar too: the assistant leaves a request in the mailbox,
and the bridge gives T3 Code a single-use approval.

### Features

- Notices for completion, failure, cancellation, questions and approvals, without polling
  T3 Code.
- Answers to pending approvals and questions, one at a time.
- An overview of your threads, read from the local database in read-only mode.
- Starting threads and sending messages through the T3 Code CLI, as a fallback.
- A durable queue: a restart loses no notices, and whatever ended during a disconnection is
  recovered.
- Only the Python standard library and tools that ship with macOS. Nothing is downloaded.

### Architecture

```
assistant --file--> inbox/ --> bridge.py --> hellt3r.py --> T3 database (read-only)
                                  |    \---> hellt3a.py --> T3's local WebSocket
assistant <--file-- outbox/ <-----+     \--> hellt3w.py --> t3 CLI
                                  |
                                  +-- notify.py <-- T3 events (local WebSocket)
                                          \--> log | local command --> your webhook
```

| Component | Role |
| --- | --- |
| `bridge/bridge.py` | daemon; reads requests from `inbox/`, checks them against an allowlist, runs them and replies in `outbox/` |
| `tools/hellt3r.py` | thread status, read-only |
| `tools/hellt3a.py` | lists and answers approvals and questions; issues and renews the token, kept in a 0600 file |
| `tools/hellt3w.py` | fallback through the `t3` CLI: `start`, `send`, `show`, `list`, `add-project` |
| `bridge/notify.py` | turns events into notices, with a SQLite queue |
| `tools/notify-webhook.sh` | optional sender: posts each notice over HTTPS to the address you configure |
| `bridge/restart-bridge.sh` | restarts the bridge when a file appears in `restart-trigger/` |
| `installer/install.py` | installs, checks and removes everything |

Design decisions are in [DESIGN.md](DESIGN.md) (in Portuguese).

### Requirements

- macOS.
- T3 Code installed and open, with its CLI at `~/.t3/bin/t3`.
- Python 3.9 or newer at `/usr/bin/python3` (comes with Apple's Command Line Tools).
- An assistant that can read and write files on this Mac.

### Installation

```sh
git clone https://github.com/Heldinhow/t3-muse-bridge.git
cd t3-muse-bridge

# 1. copy the files, load two LaunchAgents and probe the bridge
/usr/bin/python3 installer/install.py install

# 2. issue the T3 Code token (90 days; its value is never shown)
/usr/bin/python3 ~/.hell-t3-bridge/tools/hellt3a.py issue-token

# 3. check everything
/usr/bin/python3 installer/install.py status
```

Do not use `sudo`. Installed names are the project's original ones:

| Location | Contents |
| --- | --- |
| `~/.hell-t3-bridge/` | code, tokens, `notify.json` and the notice queue |
| `~/hell-t3-bridge-data/` | `inbox/`, `outbox/`, `done/`, `restart-trigger/` and logs |
| `com.hell.t3bridge`, `com.hell.t3bridge-restarter` | LaunchAgents |

To remove it: `/usr/bin/python3 installer/install.py uninstall`. Data, settings and token stay,
and the command shows how to revoke the token.

### Basic usage

Write the request under another name and rename it, so the bridge never reads half a file:

```sh
cd ~/hell-t3-bridge-data
echo '{"argv": ["python3", "hellt3a.py", "pending"]}' > inbox/request-1.tmp
mv inbox/request-1.tmp inbox/request-1.json
sleep 5; cat outbox/request-1.json
```

Each id (the file name) can only be used once. Other values for `argv`:

| `argv` | Effect |
| --- | --- |
| `["bridge-ping"]` | checks that the bridge is alive |
| `["python3", "hellt3r.py", "status"]` | overview of your threads |
| `["python3", "hellt3a.py", "answer", "<id>", "approve", "--user-approved"]` | approves one request, once (`deny` refuses it) |
| `["python3", "hellt3a.py", "answer", "<id>", "<text>"]` | answers a question |
| `["python3", "hellt3w.py", "send", "<thread>", "<message>"]` | sends a message to a thread |

The tools also run straight from a terminal, for example
`/usr/bin/python3 ~/.hell-t3-bridge/tools/hellt3r.py status`.

Before the token expires: `/usr/bin/python3 ~/.hell-t3-bridge/tools/hellt3a.py renew`.

### Notifications

A new installation starts in log mode: notices only go to `~/hell-t3-bridge-data/bridge.log`.
To receive them elsewhere, you need an HTTPS endpoint that follows this contract.

**Request:** `POST` with `Content-Type: application/json` and `Authorization: Bearer <token>`:

```json
{
  "type": "event",
  "text": "[T3] \"Build\" concluído.",
  "event": "run",
  "state": "completed",
  "title": "Build"
}
```

| Field | Values |
| --- | --- |
| `type` | always `event` |
| `text` | message ready to display, in Portuguese |
| `event` | `run` (the thread ended) or `request` (someone has to answer) |
| `state` | for `run`: `completed`, `failed`, `cancelled`; for `request`: `question`, `approval` |
| `title` | thread title, up to 80 characters, or `null` |

**Response:** only status 200 counts as delivered. Redirects are not followed.

**Failures:** notices wait in a durable queue and go out in order. After a failure there is a
new attempt every 30 s, and later notices wait. Notices older than 24 h are dropped.

To set it up, copy the token to the clipboard and save it in a 0600 file:

```sh
(umask 077; pbpaste > ~/.hell-t3-bridge/notify-token.txt)
chmod 600 ~/.hell-t3-bridge/notify-token.txt
```

Edit `~/.hell-t3-bridge/notify.json`, using the absolute path of your home folder:

```json
{
  "sender": "command",
  "argv": ["/Users/YOUR_USER/.hell-t3-bridge/tools/notify-webhook.sh", "https://example.com/your-endpoint"],
  "format": "json"
}
```

Restart with `touch ~/hell-t3-bridge-data/restart-trigger/now`. Each delivery shows up in the log
as `delivered completed (exit 0, HTTP 200)`. Any local program that reads standard input can be
a sender too; without `"format": "json"` it gets only the text.

### Security model

- **No network port.** The daemon only reads and writes files, and its connection to T3 Code is
  local. The only way out of the machine is the sender you configure, which receives thread
  titles and states. There is no telemetry.
- **Strict allowlist.** A request can only pick one of the known commands. It cannot choose a
  program, a folder or an environment variable, and nothing goes through a shell.
- **Single-use approval.** `approve` allows that one request, never the whole session, and
  requires `--user-approved`.
- **Tokens in 0600 files.** They never enter process arguments, results or logs.
- **At most one run.** An interrupted request is not repeated.

The most important limit: **whoever can write to `inbox/` has the bridge's power.**
`--user-approved` records that a person decided, but does not prove it. Only give that folder to
an assistant that asks for your confirmation before approving. `outbox/` and `done/` keep the
text of requests and messages and never expire; clean them whenever you like.

### Limitations

- macOS only.
- It depends on T3 Code's orchestration protocol 2, an internal interface tested on nightly
  `0.1.18-nightly.20261225.6800`. A T3 Code update may require changes here.
- The T3 Code token lasts 90 days and has to be renewed with `renew`.
- A notice can arrive twice if the endpoint's confirmation is lost.
- A request with several questions has to be answered in the T3 Code app.
- Notice texts are only in Portuguese.

### Tests

```sh
tests/run.sh
```

There are 160 tests, with no dependencies; they do not use your T3 Code or your installation.
Results, including runs against the real T3 Code, are in [TEST-RESULTS.md](TEST-RESULTS.md) (in
Portuguese).

### Contributing

1. Open an issue before a large change.
2. Keep to the standard library and to Python 3.9 compatibility.
3. Include a test for every behavior change and run `tests/run.sh`.
4. Leave tokens, private addresses and personal data out of code, tests and logs.

When reporting a bug, include your macOS and T3 Code versions, and review logs before pasting
them: they can contain thread titles.

### Credits

Inspired by [t3-muse](https://github.com/mzkmnk-labs/t3-muse) by mzkmnk-labs. Parts of the code
were adapted from it under the MIT license. What came from there is listed in
[third_party/README.md](third_party/README.md) (in Portuguese), and the original license is in
[third_party/t3-muse-LICENSE](third_party/t3-muse-LICENSE).

An independent project, not affiliated with the makers of Muse or T3 Code.

### License

[MIT](LICENSE).
