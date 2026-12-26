# Notificações no Muse pelo musegadget

Alternativa ao webhook (`notify-webhook.sh`, em [DESIGN.md](../DESIGN.md#notificações)), que é
o caminho recomendado porque não dá acesso ao Mac. A entrega a um Muse pareado não foi
testada.

## O que é preciso

1. **Aceitar o acesso.** O `musegadget` não é só um canal de avisos: pareado, o Muse passa
   a poder rodar qualquer comando e ler ou gravar arquivos neste Mac, com o seu
   usuário. Isso ignora a allowlist e as aprovações desta ponte. O PR não oferece um modo
   só de notificação.
2. **Token do SDK** (`mgst_...`), em gadgets.muse.ai, Account > SDK tokens.
3. **Celular com o app do Muse**, para parear por Bluetooth, com dispositivos da comunidade
   habilitados, e a permissão de Bluetooth para "Muse Gadget" no macOS.

O suporte a macOS está no [PR #702](https://github.com/meta/muse-gadget-sdk/pull/702), ainda
não integrado. Os passos fixam o commit testado aqui.

## Passos

```sh
mkdir ~/muse-gadget-sdk && cd ~/muse-gadget-sdk && git init
git fetch --depth 1 https://github.com/meta/muse-gadget-sdk.git d30f90d48ba5f5135039beed9e48aa565bf763d1
git checkout FETCH_HEAD
bash linux/install.sh --from "$PWD/linux"     # pergunta "Continue?" e pede o token, oculto
```

No app do Muse: Settings > Devices > Developer mode > Allow community devices; depois
Add Device e escolha `MG-mac`. Confira:

```sh
~/.local/bin/musegadget doctor
echo "teste" | ~/.local/bin/musegadget send-user-msg -
```

Com o teste chegando, troque o conteúdo de `~/.hell-t3-bridge/notify.json` por:

```json
{"sender": "command", "argv": ["/Users/SEU_USUARIO/.local/bin/musegadget", "send-user-msg", "-"]}
```

e reinicie com `touch ~/hell-t3-bridge-data/restart-trigger/agora`. O log deve mostrar
`notify: subscribed`; a próxima thread concluída gera o aviso no Muse. Se o envio falhar,
o aviso fica na fila por até 24 h.

Para desfazer: `bash linux/install.sh --uninstall --purge`, remover o dispositivo no app e
voltar o `notify.json` para `{"sender": "log"}`.
