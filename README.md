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
- `restaurar_backup.bat` → recria o `leilao.db` a partir de `dados/` (em outro PC, ou se o banco der problema). O banco atual vira `leilao.db.antigo`.
- No `config.json`: `"backup_github": false` desliga o envio; `"backup_pessoal": true` inclui suas compras, gastos, manutenções e favoritos. **Só ligue isso com o repositório privado.**
- Para o push funcionar, o PC precisa do git com login no GitHub (o mesmo que você usa para dar push).

## Site online (Vercel)
O mesmo app roda na Vercel em modo **só consulta**: o banco é montado a partir de `dados/` a cada deploy, as previsões vêm prontas de `dados/previsoes.json` (o modelo continua treinando no PC) e as fotos abrem direto da Copart. Registrar compras, gastos e treinar o modelo continua no PC.
1. Em vercel.com → **Add New → Project** → importe este repositório (sem mudar nada: a Vercel detecta o Flask pelo `app.py` e instala só o `requirements.txt`).
2. Em **Settings → Environment Variables**, crie `SITE_SENHA` com uma senha. O site pede essa senha (usuário pode ser qualquer coisa).
3. Cada backup que o robô sobe para o GitHub gera um deploy novo, então o site se atualiza sozinho.
