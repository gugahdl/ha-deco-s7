<!-- Este README está em português. The main README (English) is at README.md -->

<p align="center">
  <img src="assets/thumbnail.svg" alt="TP-Link Deco S7 — integração para Home Assistant" width="640">
</p>

<h1 align="center">TP-Link Deco S7 — integração para o Home Assistant</h1>

<p align="center">
  <em>Integração local, sem nuvem, para o sistema mesh TP-Link Deco S7.</em><br>
  <strong>🇧🇷 README em português · 🇬🇧 English: <a href="README.md">README.md</a></strong>
</p>

<p align="center">
  <img alt="version" src="https://img.shields.io/badge/version-1.1.0-blue">
  <img alt="HACS" src="https://img.shields.io/badge/HACS-custom-orange">
  <img alt="HA" src="https://img.shields.io/badge/Home%20Assistant-2024.11%2B-41BDF5">
  <img alt="local" src="https://img.shields.io/badge/iot__class-local__polling-green">
</p>

---

Integração nativa do Home Assistant para o sistema mesh **TP-Link Deco S7**. Ela conversa com
o roteador **inteiramente na sua LAN** — sem conta na nuvem, sem servidor intermediário —
usando a API local do Deco (protocolo vxWorks **RSA + AES**, obtido por engenharia reversa)
mais **UPnP** para os contadores exatos de tráfego WAN.

> **Feita especificamente para o Deco S7.** O S7 usa um protocolo local mais antigo do que a
> maioria dos modelos Deco atuais, então precisa de uma integração dedicada — esta é feita sob
> medida pra ele. Começou como um add-on do Home Assistant (um pequeno servidor Flask REST) e
> foi reescrito como um `custom_component`.

> **Desde a v1.1.0 também funciona com Decos LuCI como roteador principal**, testado ao vivo num
> **Deco BE22 V1 (firmware 1.3.5)** com um S7 como satélite cabeado. O protocolo é detectado no
> primeiro login: LuCI (`/cgi-bin/luci/;stok=/login?form=keys|auth|login`) ou a sessão vxWorks
> antiga do S7. Os caminhos do UPnP são descobertos por SSDP, porque o miniupnpd do BE22 os troca
> a cada boot, e os contadores dele **não** vêm invertidos (ao contrário do S7).

## Funcionalidades

- **`device_tracker` por cliente** — uma entidade de presença por dispositivo conectado
  (agregado por MAC, então funde com o que outras integrações já expõem). IP, tipo de conexão,
  sinal, velocidade ao vivo (kB/s **e** Mbps) e consumo mensal estimado ficam nos atributos.
  Você escolhe exatamente quais clientes viram entidade via uma **lista de permissão** nas
  *Opções*.
- **Sensores de velocidade por cliente** — sensores dedicados e graficáveis de **download/upload**
  em **Mbit/s** (mesma unidade que o app do Deco mostra), desabilitados por padrão — habilite
  nos aparelhos que te interessam. O poller rápido atualiza a cada **3 s** (como o app) por padrão.
- **Consumo exato de WAN** via UPnP — total / hoje / mês / download / upload, com
  `state_class: total_increasing` (entra nas estatísticas de longo prazo e no painel de
  Energia). **À prova de wrap** (lida com o estouro do contador de 32 bits e com reboots) e
  guarda um histórico diário/mensal que o app da TP-Link descarta.
- **Consumo mensal estimado por cliente** — o roteador só expõe a velocidade *instantânea* por
  cliente, não os bytes acumulados; então o consumo é estimado integrando velocidade × tempo
  (inclui tráfego de LAN; não é exato). Bom o suficiente para um ranking por dispositivo.
- **Info mesh / roteador** — nós Deco com sinal / pai / tipo de backhaul, status da WAN (com
  IPv4 nativo), IP externo, versão de firmware, SSID do Wi-Fi e **CPU / memória** (obs.: o
  firmware entrega esses valores cacheados, mudam devagar).
- **Ler os logs dos nós** — um serviço `deco_s7.fetch_syslog` e um botão **Baixar syslog**
  puxam o syslog local do **Deco principal e de cada satélite**, salvam em `config/deco_logs/`
  e mostram as últimas linhas numa notificação. (O principal é lido pela própria sessão da
  integração; os satélites, logando direto em cada nó.)
- **Switch de pausar/retomar** — o Deco só aceita **uma** sessão de administração por vez,
  então abrir o app oficial briga com a integração pela sessão. Desligue o **Atualização
  automática (polling)** antes de abrir o app e ligue de volta depois.
- **Controles** — botão `Reiniciar` (todos os nós) + botões de reboot por nó + serviço
  `deco_s7.reboot` (um nó por MAC). Um botão `Zerar contador de WAN` (diagnóstico, desabilitado
  por padrão).
- **Config Flow** — tudo pela UI, sem YAML. Troque a senha, escolha os clientes rastreados e
  ajuste os intervalos e o offset de fuso nas *Opções*.

## Entidades

| Entidade | Tipo | Observações |
|---|---|---|
| Clientes conectados | sensor | contagem de clientes online; lista enxuta nos atributos |
| Nós Deco | sensor | lista de nós + topologia mesh nos atributos |
| Status da WAN | sensor | `wan` + `wan_ipv4` nativo nos atributos |
| CPU / Memória | sensor | saúde do roteador (cacheado, muda devagar) — diagnóstico |
| Total de dados (histórico) | sensor | bytes WAN exatos (GB), acumulado desde o setup/último reset, `total_increasing` |
| Consumo de hoje / do mês | sensor | bytes WAN exatos do dia / mês corrente |
| Download total / Upload total | sensor | GB, `total_increasing` |
| Uso de dados mensal | sensor | consumo **estimado por cliente** no mês; ranking em `clients` |
| Histórico de consumo | sensor | histórico diário/mensal nos atributos — diagnóstico |
| Firmware / SSID do Wi-Fi | sensor | diagnóstico (firmware desabilitado por padrão) |
| IP externo | sensor | via UPnP |
| Status do nó | sensor | um por nó Deco (o master é fundido no device do hub) |
| Velocidade de download / upload | sensor | **Mbit/s**, um par por cliente rastreado, desabilitado por padrão |
| `device_tracker.<cliente>` | device_tracker | um por cliente na lista de permissão (presença + atributos) |
| Atualização automática (polling) | switch | pausa/retoma o polling do roteador |
| Reiniciar (todos / por nó) · Baixar syslog · Zerar contador de WAN | button | |

> **Peculiaridade do UPnP:** no Deco S7 os contadores UPnP vêm **trocados** — `TotalBytesSent`
> é na verdade **download** e `TotalBytesReceived` é **upload** (confirmado por teste
> controlado). A integração já corrige isso. O UPnP conta só o tráfego **WAN** (não a LAN
> interna), então lê menos que o app da TP-Link, que inclui a LAN.

## Requisitos

- Um Deco S7 acessível na sua LAN, com a **senha local de administrador** (a mesma para logar no aplicativo deco).
- Home Assistant **2024.11** ou mais novo.
- `pycryptodome` — instalado automaticamente (declarado no manifest).

## Instalação

### HACS (repositório personalizado)

1. HACS → ⋮ → **Repositórios personalizados** → adicione
   `https://github.com/gugahdl/ha-deco-s7` na categoria **Integração**.
2. Instale **TP-Link Deco S7** e reinicie o Home Assistant.
3. **Configurações → Dispositivos e Serviços → Adicionar Integração → TP-Link Deco S7**,
   informe host + senha.

### Manual

Copie `custom_components/deco_s7/` para o seu `config/custom_components/`, reinicie e adicione
a integração pela UI.

## Configuração (Opções)

Tudo pela UI. Nas **Opções** da integração você pode:

- **Clientes a rastrear** — a lista de permissão: só os clientes escolhidos viram
  `device_tracker` + sensores de velocidade. Vazio = nenhum (opt-in do zero).
- **Nova senha** — troca a senha de admin (validada antes de salvar).
- **Intervalo da velocidade dos clientes** — 3 / 15 / 30 / 60 / 120 s (3 s = igual ao app).
- **Intervalo dos dados gerais** — nós / WAN / CPU (padrão 30 s).
- **Intervalo do UPnP** — totais de WAN (padrão 60 s).
- **Offset de fuso (minutos)** — para os baldes diário/mensal de WAN (ex.: `-180` = UTC-3).

## Como funciona

O Deco S7 não expõe a API web mais nova dos modelos Deco mais recentes. Em vez disso, ele fala
um esquema **vxWorks** mais antigo por socket cru:

1. `POST /?code=7` → desafio; o id de sessão é uma cifra XOR do desafio + `MD5(senha)`.
2. Um handshake de chave (GDPR) devolve uma chave pública **RSA**.
3. A senha é cifrada em RSA para logar; um par de chave/IV **AES** é registrado no roteador.
4. As chamadas de API são `POST /admin/<endpoint>?form=<form>` com cabeçalho assinado em RSA e
   corpo JSON cifrado em AES; as respostas são JSON decifrado em AES.

Os contadores de bytes da WAN vêm do serviço **UPnP IGD** do roteador. Veja
`custom_components/deco_s7/deco_api.py` e `upnp_client.py`.

## Limitações & observações

- **Sessão única.** O Deco aceita uma sessão de admin por vez. Normalmente a integração é a
  única, então o polling rápido é tranquilo — mas enquanto o **app oficial estiver aberto**, os
  dois brigam pela sessão (use o switch de pausar). O polling em si é leve: a CPU não se mexe
  nem a 3 s.
- **CPU / memória vêm cacheados pelo firmware** — atualizam devagar, não a cada segundo.
- **Os bytes exatos por cliente não estão disponíveis localmente** — esse dado fica na
  nuvem/app. Aqui o consumo por cliente é uma *estimativa* local.
- **A superfície de escrita é limitada.** A API de leitura é rica e confiável; na escrita só o
  `reboot` está confirmado. O firmware expõe muitos outros setters (bloquear cliente, QoS, LED,
  encaminhamento de portas, agendamento de reboot…) mas cada um precisa ter o `form`/payload
  exato descoberto antes. Conforme forem mapeados, aparecerão aqui como switches/selects (ex.:
  um switch de **bloquear** em cada cliente — por isso os clientes são devices de 1ª classe).

## Aviso legal

Este é um projeto **não-oficial, da comunidade**. **Não é afiliado, autorizado ou endossado
pela TP-Link**. "TP-Link" e "Deco" são marcas de seus respectivos donos e são usadas aqui só
para descrever compatibilidade. A integração conversa **apenas com um aparelho que você
possui, na sua própria rede, com as suas credenciais**; não empacota nem redistribui firmware,
software ou certificados da TP-Link. Foi feita por engenharia reversa da API **local** do
aparelho, para **interoperabilidade** e uso pessoal. Sem garantias — **use por sua conta e
risco**.

## Créditos

Engenharia reversa do protocolo local e o add-on original pelo autor do projeto, com a ajuda do
Claude Code.

## Licença

[MIT](LICENSE).
