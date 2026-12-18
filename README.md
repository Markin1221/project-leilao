# project-leilao

Análise e gestão de compra/venda de motos de leilão (Copart – Vitória de Santo Antão, pátio 92).

## Rodar
Precisa do Python 3.10+ (python.org, marque "Add to PATH").
- `iniciar.bat` → abre o site. PC: http://localhost:5000 · Celular (mesma Wi-Fi): http://IP-DO-PC:5000
- `atualizar_lotes.bat` → puxa as motos dos próximos leilões do pátio e manda alertas
- `ao_vivo.bat` → acompanha o leilão de hoje e grava por quanto cada moto saiu
- `agendar.bat` → (uma vez) agenda o atualizar todo dia 20h e o ao vivo toda quinta 8h15

## Configurar (`config.json`, criado na 1ª execução)
- `taxas_padrao`, `documentacao_padrao`, `frete_local`, `frete_outro_patio`: custos usados nas sugestões
- `interesses`: motos que geram alerta, ex. `{"modelo": "CG 160", "ano_min": 2020, "lance_ate": 12000}`
- `telegram_token` / `telegram_chat_id`: pra receber alertas no celular (crie um bot com o @BotFather)
- `navegador_visivel`: `true` se a Copart bloquear o robô

## Telas
Painel · Sugestões (lotes + lance máximo) · Calculadora · Histórico (valores de arremate)

Dados em `leilao.db` (fora do git). Uma cópia em texto fica em `dados/` (ver Backup).

## Análise e Previsão
- **Análise**: todos os lotes do banco com filtros por tudo (tipo, marca, modelo, condição, monta, comitente, período, FIPE...), gráficos, mapa condição × monta, ranking de modelos, tabela dinâmica e exportação CSV.
- **Previsão**: treina um modelo (gradient boosting, scikit-learn) que prevê o arremate em % da FIPE. Mostra se já há dados suficientes, o ritmo de entrada e quando cada meta é atingida. As previsões aparecem nas Sugestões e na ficha de cada lote. O modelo fica em `modelo/` (fora do git).

## Backup no GitHub
No fim de cada `atualizar_lotes.bat`, `ao_vivo.bat` e `buscar_resultados.bat`, o robô exporta o banco para `dados/` (arquivos `.jsonl`, uma linha por registro, divididos por mês) e faz `git commit` + `git push` sozinho. Só o que mudou vai para o histórico, então o repositório continua leve.
- `backup.bat` → faz o backup na hora.
- `restaurar_backup.bat` → devolve para o Neon tudo o que está em `dados/` (junta com o que já existe, não apaga nada). Útil se o banco online for perdido.
- No `config.json`: `"backup_github": false` desliga o envio; `"backup_pessoal": true` inclui suas compras, gastos, manutenções e favoritos. **Só ligue isso com o repositório privado.**
- Para o push funcionar, o PC precisa do git com login no GitHub (o mesmo que você usa para dar push).

## Banco online (Neon) e site (Vercel)
Dois bancos, cada um com seu papel:
- **SQLite no PC** (`leilao.db`): é onde o robô grava. Fica de backup completo.
- **Postgres no Neon**: é o que o site usa (e o Arremate do PC também, quando o `.env` existe). Compras, gastos, manutenções, favoritos e desenhos feitos pelo site ou pelo PC vão direto para ele.

O robô, em cada rodada (`atualizar_lotes`, `ao_vivo`, `buscar_resultados`):
1. **recebe** do Neon seus dados (compras, gastos, favoritos...) e guarda cópia no SQLite;
2. grava os lotes no SQLite;
3. **envia** para o Neon só o que mudou (lotes, fotos, lances, situação dos favoritos, previsões e o config);
4. faz o backup em texto em `dados/` e sobe para o GitHub.
No ao vivo, envia a cada 5 minutos, então dá para acompanhar o leilão pelo site.

### Primeira vez
1. No Neon, crie o projeto e copie a **Connection string** (de preferência a com `-pooler`).
2. Na pasta do projeto, crie o arquivo `.env` (veja `.env.example`) com a linha `DATABASE_URL=...`. Ele fica fora do git.
3. Rode `migrar_para_neon.bat`: copia o `leilao.db` inteiro para o Neon.
4. Na Vercel: **Add New → Project** → importe este repositório. Em **Settings → Environment Variables** crie `DATABASE_URL` (a mesma do `.env`) e `SITE_SENHA` (senha para abrir o site). Faça o deploy.

Depois disso não precisa fazer nada: o robô mantém o Neon atualizado. `sincronizar.bat` sincroniza na hora.

### O que só funciona no PC
Buscar lote novo na Copart, conferir favoritos agora e treinar o modelo usam o navegador ou o scikit-learn, que não rodam na Vercel. No site, um favorito de lote que ainda não está no banco é guardado e o robô busca os dados dele na próxima rodada. As previsões aparecem no site do jeito que o PC calculou no último treino ou rodada.
