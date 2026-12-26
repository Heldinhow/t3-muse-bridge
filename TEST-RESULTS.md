# Resultado dos testes

26/12/2026, macOS, Python 3.9.6, T3 Code 0.1.18-nightly.20261225.6800.

## Automatizados (`tests/run.sh`)

```
test_bridge.Allowlist: 3 - OK
test_bridge.Daemon: 3 - OK
test_bridge.Mailbox: 9 - OK
test_hellt3a.AnswerArgumentsTest: 10 - OK
test_hellt3a.AnswerTest: 16 - OK
test_hellt3a.ConnectionTest: 12 - OK
test_hellt3a.IssueTokenTest: 8 - OK
test_hellt3a.PendingTest: 8 - OK
test_hellt3a.RenewTest: 38 - OK
test_hellt3r.T3rStatusV2Test: 14 - OK
test_hellt3r.T3rTest: 7 - OK
test_hellt3w.BuildCall: 2 - OK
test_hellt3w.Cli: 3 - OK
test_installer.Installer: 4 - OK
test_installer.NoOutsideContact: 1 - OK
test_notify.Delivery: 3 - OK
test_notify.Live: 1 - OK
test_notify.Reduction: 10 - OK
test_notify.Settings: 3 - OK
test_notify.Titles: 2 - OK
test_notify.Webhook: 3 - OK
total: 160, OK
```

## Contra um servidor T3 real, descartável

Servidor da mesma versão, com home e dados próprios numa pasta temporária, rede externa
e escrita fora dela bloqueadas por `sandbox-exec`. O token valia só para ele, e tudo foi
apagado no fim. O T3 em uso não recebeu token nem alteração.

| Verificado | Resultado |
| --- | --- |
| `issue-token`, `pending`, `renew` | ok; arquivo 0600 e sessão antiga revogada |
| `add-project` e `list` direto; `start` pela ponte | ok; `start` recusado pelo T3 por falta de modelo no projeto, erro repassado |
| daemon: ping, status, pending, answer | ok |
| notificação de run que falhou, ao vivo | ok, com título saneado |
| pergunta: `answer` | ok; T3 gravou a resposta como resolvida |
| aprovação sem `--user-approved` | recusada pela ponte |
| aprovação com `--user-approved` | T3 aceitou o comando e parou na entrega: a sessão do provedor era fictícia |

Pedidos pendentes foram semeados no banco descartável.

## Neste Mac, em produção (26/12/2026)

| Verificado | Resultado |
| --- | --- |
| Instalação no launchd | ok; os dois LaunchAgents carregados e as três sondas respondendo |
| `issue-token` | ok; arquivo 0600, validade de 90 dias |
| Aprovação real | ok; thread de teste em approval-required (Pi, DeepSeek V4.1 Flash) pediu um `echo` de teste às 09:05:11; `approve --user-approved` às 09:05:24; o comando rodou e a thread concluiu às 09:05:27 |
| Notificações dessa thread | ok no log: "espera sua aprovação" e "concluído" |
| Restarter | ok; um arquivo em `restart-trigger/` causou um só reinício (pid 5382 para 5699, `kickstart exit=0`), a pasta ficou vazia e `bridge-ping` voltou a responder |

## musegadget no macOS (PR #702, ainda aberto)

Commit `d30f90d48ba5f5135039beed9e48aa565bf763d1` de meta/muse-gadget-sdk, testado numa
pasta temporária com rede externa bloqueada. Nada dele foi instalado.

| Verificado | Resultado |
| --- | --- |
| Dependências por hash e auxiliar Bluetooth em Swift | instalam e compilam |
| Testes de Bluetooth, pareamento, serviço, envio, configuração e conexão | passam |
| `musegadget run` | sobe, abre o socket e para em "not paired" |
| Nosso sender com a CLI `send-user-msg -` real | a mensagem chega intacta a um serviço simulado; sem serviço, o erro mantém o aviso na fila |

Na primeira rodada houve falhas porque o sandbox bloqueava pastas temporárias; com elas
liberadas, os arquivos afetados passaram.

O teste revelou um defeito nosso: o sender desistia em 15 s, mas o `musegadget` pode
levar 90 s, o que podia duplicar avisos. O limite agora é 100 s.

## Webhook (26/12/2026)

| Verificado | Resultado |
| --- | --- |
| Endpoint sem token | responde 401, com TLS válido |
| Evento real | ok; uma thread de teste concluiu e às 09:18:06 o log registrou `delivered completed (exit 0, HTTP 200)`; fila vazia depois |
| Status 302, 401 e 500, token danificado e URL inválida | recusados sem expor token nem resposta (testes automáticos, servidor local) |

O 200 prova que o endpoint aceitou o evento. O que o destino
faz com ele depois não é visível deste Mac.
