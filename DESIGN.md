# t3-muse-bridge: desenho

Ponte entre o Muse e o T3 Code deste Mac. São dois caminhos independentes:

1. **Operações**: o MCP do próprio T3 é o caminho principal. `hellt3w.py` é a
   contingência, pela CLI `t3 thread`.
2. **Ponte local**: uma mailbox de arquivos para status, aprovações e perguntas,
   mais um ouvinte de eventos que gera notificações.

```
Muse --arquivo--> inbox/ -> bridge.py --> hellt3r.py --> statev2.sqlite (só leitura)
                               |     \--> hellt3a.py --> ws://127.0.0.1 (T3)
Muse <--arquivo-- outbox/ <----+      \-> hellt3w.py --> ~/.t3/bin/t3
                               |
                               +-- notify.py <-- subscribeShell -- ws://127.0.0.1 (T3)
                                        \--> log | comando local (stdin), ex.: notify-webhook.sh --https--> endpoint
```

## Onde fica cada coisa

| Pasta | Conteúdo |
| --- | --- |
| `~/.hell-t3-bridge/` (0700) | código instalado, `tools/.hellt3a-token`, `notify.json`, `notify-token.txt`, `notify.sqlite` |
| `~/hell-t3-bridge-data/` (0700) | `inbox/`, `outbox/`, `done/`, `restart-trigger/`, logs |

Código, token e a configuração que escolhe um executável ficam fora da pasta em
que o Muse escreve.

## Mailbox

Pedido `inbox/<id>.json` (gravar com outro nome e renomear):

```json
{"id": "abc", "argv": ["python3", "hellt3a.py", "pending"], "timeout": 60}
```

`id` é opcional e deve ser igual ao nome do arquivo: `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`.
Qualquer outra chave, inclusive `env`, recusa o pedido.

Resposta `outbox/<id>.json`: `ok`, `exit_code`, `stdout`, `stderr`, `truncated`,
`finished_at` e, se houver, `error`. `ok: true` só diz que a ferramenta rodou; o
resultado dela está em `exit_code`.

Comandos aceitos:

- `bridge-ping`
- `python3 hellt3r.py schema|health|status`
- `python3 hellt3a.py issue-token|pending|renew`
- `python3 hellt3a.py answer <id> <texto>` ou `answer <id> approve|deny --user-approved`
- `python3 hellt3w.py start|send|show|list|add-project ...`

Decisões:

- **No máximo uma execução.** O pedido é gravado em `done/` e sai de `inbox/`
  antes de rodar. Se a ponte cair no meio, o resultado é "interrupted" e nada se
  repete: duplicar um `send` é pior que pedir de novo. Um id nunca roda duas vezes.
- **Uma só validação.** O daemon importa `parse_answer` e `build_call` das próprias
  ferramentas, então a mailbox e a linha de comando não divergem.
- **Duas filas.** Chamadas com `--wait` têm fila própria, para uma aprovação não
  ficar presa atrás de um agente trabalhando.
- **Saída limitada na leitura**: 200 kB por stream; o resto é descartado sem ir
  para a memória. O timeout encerra o grupo de processos inteiro.
- **Auditoria sem conteúdo de saída**: `done/<id>.request.json` tem os bytes exatos
  do pedido; `done/<id>.result.json` tem código, horários, tamanhos e hashes.

## Protocolo do T3 (orquestração, versão 2)

`GET /ws?orchestrationProtocol=2` com `Authorization: Bearer`. Uma mensagem JSON por
frame: `Request {id, tag, payload, headers}`, `Chunk {requestId, values}` (respondido
com `Ack`), `Exit {requestId, exit}` e `Interrupt`. Chamadas usadas:

- `orchestration.subscribeShell`: snapshot e depois `thread.updated`.
- `orchestration.getThreadProjection` com `fields`, só para as coleções necessárias.
- `orchestration.dispatchCommand` com `runtime-request.respond`.

Sem token o servidor responde 401; sem a versão, 426. É uma interface interna do T3,
sem garantia de estabilidade: uma atualização pode exigir ajuste aqui.

`approve` vira `accept` e `deny` vira `decline`. `acceptForSession` e `acceptAlways`
não existem no código. Se o pedido não oferece a decisão, a resposta é recusada.

## Notificações

Cada fato tem identidade durável (`run + id`, `request + id`) e entra na fila uma vez.

- O que terminou antes da primeira partida é histórico e não notifica; pedidos ainda
  pendentes notificam, porque alguém precisa responder.
- Ao reconectar, threads que mudaram têm os runs consultados e o que terminou no
  intervalo é reportado. O mesmo vale para um run trocado por outro da fila antes de
  aparecer como terminado.
- `interrupted` e `cancelled` do T3 aparecem como "cancelada".
- Subagentes só notificam pedidos, nunca término.
- A entrega é em ordem e pelo menos uma vez: uma queda entre enviar e apagar da fila
  pode repetir um aviso. Avisos com mais de 24 h são descartados.

`~/.hell-t3-bridge/notify.json` é lido quando a ponte inicia:

```json
{"sender": "log"}
{"sender": "command", "argv": ["/caminho/absoluto/musegadget", "send-user-msg", "-"]}
{"sender": "command", "argv": ["/Users/<você>/.hell-t3-bridge/tools/notify-webhook.sh", "https://<host>/<caminho>"], "format": "json"}
```

A mensagem vai só por stdin: o texto pronto ou, com `"format": "json"`, um objeto:

```json
{"type": "event", "text": "[T3] \"Build\" concluído.", "event": "run", "state": "completed", "title": "Build"}
```

`event` é `run` (`state`: `completed`, `failed`, `cancelled`) ou `request` (`question`,
`approval`). `title` pode ser `null`. O título perde controles, bidi e caracteres
invisíveis, vira uma linha de até 80 caracteres e troca aspas duplas. Ids não aparecem.

No terceiro modo, `tools/notify-webhook.sh` faz um POST desse objeto, com o token
de `~/.hell-t3-bridge/notify-token.txt` (0600) em `Authorization: Bearer`. Só a resposta 200
conta como entregue; redirecionamentos não são seguidos e não há proxy. Cada entrega registra
`delivered completed (exit 0, HTTP 200)`. Uma falha registra o motivo uma vez, por exemplo
`exit 22, HTTP 401` ou o código do `curl`, e é tentada de novo a cada 30 s. Como a entrega é
em ordem, os avisos seguintes esperam. O corpo da resposta nunca vai para o log.

A alternativa pelo `musegadget`, que dá ao Muse acesso total ao Mac, está em
[docs/musegadget.md](docs/musegadget.md).

## Segurança

Garantido pelo código:

- A ponte só abre o WebSocket para `127.0.0.1` ou `::1`, no endereço lido de
  `server-runtime.json`; host não local é recusado. Não há telemetria nem porta aberta.
- A única saída da máquina é o sender escolhido em `notify.json`. O
  webhook usa TLS verificado e recebe o título e o estado das threads. O endereço fica só
  na configuração. O token não aparece em argv, ambiente nem log.
- O token vai do stdout da CLI direto para um arquivo 0600, criado com `O_EXCL`. Ao ser
  lido, precisa ser arquivo regular, do usuário, 0600 e não link. Não entra em log,
  argv nem resultado. (O processo o lê do arquivo na hora de conectar.)
- Sem shell; ambiente dos filhos por lista fixa; ids sem `/`; abertura com `O_NOFOLLOW`.
- `renew` só revoga a sessão antiga quando as listas de antes e depois a identificam.

Limites que continuam existindo:

- **Quem escreve em `inbox/` tem o poder da ponte.** `--user-approved` registra que
  uma pessoa decidiu, mas não prova. Qualquer processo com o seu usuário pode criar
  esse arquivo. A garantia real é o Muse só enviá-lo após a sua confirmação.
- `start` e `send` dão instruções a agentes que executam código nos seus projetos.
- `t3 thread send` para uma thread parada numa pergunta é entregue como resposta a ela.
- `outbox/` guarda resumos de comandos e perguntas, e `done/` guarda as mensagens
  enviadas. São 0600, mas não expiram: limpe quando quiser.

## Reinício

`com.hell.t3bridge-restarter` observa `restart-trigger/`. Qualquer arquivo ali causa um
`kickstart` de `com.hell.t3bridge`, no domínio do usuário e sem direitos extras. O
conteúdo do arquivo nunca é lido.
