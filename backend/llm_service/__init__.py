"""
Pacote `llm_service`: imagem e configuração do serviço `healthai-llm` (F3, passo 3.10).

Contém só o que o serviço de inferência precisa para ser construído e publicado: o Dockerfile do
`llama-server` em modo router e o gerador do preset de modelos a partir do registro. Este pacote
NÃO é copiado para a imagem do backend (ver `backend/.dockerignore`) e não importa `app.*`.
"""
