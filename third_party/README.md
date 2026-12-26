# Código de terceiro

Parte deste repositório deriva de [mzkmnk-labs/t3-muse](https://github.com/mzkmnk-labs/t3-muse),
commit `93ec71edb8b1404f1fccf055128784a48348e874`, licença MIT
([t3-muse-LICENSE](t3-muse-LICENSE); o aviso precisa acompanhar as cópias).
Não há dependência em tempo de execução: nada é baixado nem atualizado de lá.

O trabalho começou como clean-room. Depois decidimos aproveitar o que fosse
seguro; a partir daí o projeto original foi lido por inteiro (tools, bridge, installer)
antes de qualquer cópia. Não é, portanto, uma reimplementação clean-room.

| Aqui | Origem | O que mudou |
| --- | --- | --- |
| `tools/hellt3a.py` | adaptado de `t3a.py` | nomes próprios (token, sessão, variáveis); pede só `runtimeRequests` e `turnItems`; teto no arquivo de token; recusa NUL |
| `tools/hellt3r.py` | adaptado de `t3r.py` | modo `immutable` só quando não há WAL, para não ler dado velho ou inconsistente |
| `tests/test_hellt3a.py`, `tests/test_hellt3r.py` | adaptados | nomes e caminhos |
| `bridge/notify.py` | ideias e `clean_title` | redutor, fila e configuração reescritos; sem SSH |
| `bridge/bridge.py`, `tools/hellt3w.py`, `installer/`, plists, restarter e demais testes | escritos aqui | mesma arquitetura |

Não trazido: sender por SSH, instalador npm, skills e hooks do Claude.
