"""
Backend message localization.

Services keep writing their messages in Spanish (es-MX, the source language).
Before a JSON response leaves the API, `localize_payload` swaps every
user-facing text ("message", "label", "error", "component") for its en-US / pt-BR version
according to the X-Studio-Lang header sent by the UI.

CATALOG maps each Spanish template to its translations. Templates may carry
{placeholders}; the matching values are captured from the Spanish text and
re-inserted in the translation. Unknown texts are returned unchanged.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

SUPPORTED_LANGS = ("es-MX", "en-US", "pt-BR")
SOURCE_LANG = "es-MX"
LOCALIZED_KEYS = ("message", "label", "error", "component")

CATALOG: Dict[str, Dict[str, str]] = {
    # ── Configuration & Azure Container Registry (app.py, acr_service.py) ──
    "Configuración guardada y sesión iniciada exitosamente en Azure Container Registry": {
        "en-US": "Settings saved and signed in to Azure Container Registry",
        "pt-BR": "Configuração salva e sessão iniciada no Azure Container Registry",
    },
    "Configuración guardada, pero falló la autenticación con Azure Container Registry: {detail}": {
        "en-US": "Settings saved, but authentication with Azure Container Registry failed: {detail}",
        "pt-BR": "Configuração salva, mas a autenticação no Azure Container Registry falhou: {detail}",
    },
    "Token Azure validado, pero Docker login falló: {detail}": {
        "en-US": "Azure token validated, but Docker login failed: {detail}",
        "pt-BR": "Token do Azure validado, mas o login do Docker falhou: {detail}",
    },
    "{msg} y Docker Engine autenticado": {
        "en-US": "{msg}; Docker Engine authenticated",
        "pt-BR": "{msg}; Docker Engine autenticado",
    },
    "Credenciales de Azure no configuradas": {
        "en-US": "Azure credentials are not configured",
        "pt-BR": "Credenciais do Azure não configuradas",
    },
    "Credenciales de Azure no configuradas. Por favor dirígete a la pestaña 'Ajustes' (⚙️) o abre el asistente inicial para configurar tu usuario y contraseña de Azure.": {
        "en-US": "Azure credentials are not configured. Go to the 'Settings' tab (⚙️) or open the setup wizard to enter your Azure username and password.",
        "pt-BR": "Credenciais do Azure não configuradas. Acesse a aba 'Configurações' (⚙️) ou abra o assistente inicial para configurar seu usuário e senha do Azure.",
    },
    "Faltan credenciales obligatorias (Registry, Usuario o Contraseña)": {
        "en-US": "Required credentials are missing (Registry, Username or Password)",
        "pt-BR": "Faltam credenciais obrigatórias (Registry, Usuário ou Senha)",
    },
    "Autenticación exitosa con Azure Container Registry": {
        "en-US": "Successfully authenticated with Azure Container Registry",
        "pt-BR": "Autenticação no Azure Container Registry realizada com sucesso",
    },
    "Fallo de autenticación ({status}): {detail}": {
        "en-US": "Authentication failed ({status}): {detail}",
        "pt-BR": "Falha na autenticação ({status}): {detail}",
    },
    "Error de conexión: {detail}": {
        "en-US": "Connection error: {detail}",
        "pt-BR": "Erro de conexão: {detail}",
    },
    "Fallo al autenticar Docker con Azure Container Registry: {detail}": {
        "en-US": "Failed to authenticate Docker with Azure Container Registry: {detail}",
        "pt-BR": "Falha ao autenticar o Docker no Azure Container Registry: {detail}",
    },

    # ── Firebase (env_service.py) ──
    "La cuenta de servicio no es un JSON válido": {
        "en-US": "The service account is not valid JSON",
        "pt-BR": "A conta de serviço não é um JSON válido",
    },
    "El JSON no corresponde a una cuenta de servicio de Firebase (falta type, private_key o client_email)": {
        "en-US": "The JSON is not a Firebase service account (type, private_key or client_email is missing)",
        "pt-BR": "O JSON não corresponde a uma conta de serviço do Firebase (falta type, private_key ou client_email)",
    },
    "A la configuración web le faltan campos: {fields}": {
        "en-US": "The web configuration is missing fields: {fields}",
        "pt-BR": "Faltam campos na configuração web: {fields}",
    },
    "La VAPID key no tiene el formato esperado (clave pública de Cloud Messaging > Web Push certificates)": {
        "en-US": "The VAPID key doesn't have the expected format (public key from Cloud Messaging > Web Push certificates)",
        "pt-BR": "A VAPID key não tem o formato esperado (chave pública de Cloud Messaging > Web Push certificates)",
    },
    "Faltan datos: se necesitan la cuenta de servicio, la configuración web y la VAPID key": {
        "en-US": "Missing data: the service account, the web configuration and the VAPID key are required",
        "pt-BR": "Faltam dados: são necessários a conta de serviço, a configuração web e a VAPID key",
    },
    "La cuenta de servicio es del proyecto '{key_project}' pero la configuración web es de '{web_project}'; deben ser del mismo proyecto de Firebase": {
        "en-US": "The service account belongs to project '{key_project}' but the web configuration belongs to '{web_project}'; both must be from the same Firebase project",
        "pt-BR": "A conta de serviço é do projeto '{key_project}', mas a configuração web é de '{web_project}'; ambas devem ser do mesmo projeto do Firebase",
    },
    "Firebase configurado con el proyecto {project}": {
        "en-US": "Firebase configured with project {project}",
        "pt-BR": "Firebase configurado com o projeto {project}",
    },

    # ── Quadient Cloud for the Digital Advantage inbox (env_service.py) ──
    "La URL de Quadient Cloud debe tener el formato https://<empresa>.quadientcloud.eu": {
        "en-US": "The Quadient Cloud URL must look like https://<company>.quadientcloud.eu",
        "pt-BR": "A URL do Quadient Cloud deve ter o formato https://<empresa>.quadientcloud.eu",
    },
    "El Application ID debe ser numérico": {
        "en-US": "The Application ID must be numeric",
        "pt-BR": "O Application ID deve ser numérico",
    },
    "Falta el Client ID de la aplicación": {
        "en-US": "The application's Client ID is missing",
        "pt-BR": "Falta o Client ID da aplicação",
    },
    "Quadient Cloud configurado ({url})": {
        "en-US": "Quadient Cloud configured ({url})",
        "pt-BR": "Quadient Cloud configurado ({url})",
    },

    # ── Services view design (env_service.py) ──
    "Diseño guardado": {
        "en-US": "Design saved",
        "pt-BR": "Design salvo",
    },
    "Diseño restablecido": {
        "en-US": "Design reset",
        "pt-BR": "Design restaurado",
    },
    "Diseño inválido": {
        "en-US": "Invalid design",
        "pt-BR": "Design inválido",
    },

    # ── Scaler configuration backup (env_service.py) ──
    "Este ambiente no tiene Scaler": {
        "en-US": "This environment has no Scaler",
        "pt-BR": "Este ambiente não tem Scaler",
    },
    "Scaler no está en ejecución; activa el ambiente primero": {
        "en-US": "Scaler is not running; activate the environment first",
        "pt-BR": "O Scaler não está em execução; ative o ambiente primeiro",
    },
    "Scaler no devolvió su configuración ({status}): {detail}": {
        "en-US": "Scaler didn't return its configuration ({status}): {detail}",
        "pt-BR": "O Scaler não retornou sua configuração ({status}): {detail}",
    },
    "Scaler devolvió una respuesta que no es JSON": {
        "en-US": "Scaler returned a response that isn't JSON",
        "pt-BR": "O Scaler retornou uma resposta que não é JSON",
    },
    "El archivo no es una configuración exportada de Scaler (falta internalSettings)": {
        "en-US": "The file is not an exported Scaler configuration (internalSettings is missing)",
        "pt-BR": "O arquivo não é uma configuração exportada do Scaler (falta internalSettings)",
    },
    "Elige al menos un módulo para importar": {
        "en-US": "Choose at least one module to import",
        "pt-BR": "Escolha pelo menos um módulo para importar",
    },
    "Configuración importada en Scaler ({count} módulos)": {
        "en-US": "Configuration imported into Scaler ({count} modules)",
        "pt-BR": "Configuração importada no Scaler ({count} módulos)",
    },
    "Scaler solo importa configuración con todos los workflows sin desplegar: repliégalos (Undeploy) en Scaler, importa y vuelve a desplegarlos": {
        "en-US": "Scaler only imports a configuration while no workflow is deployed: undeploy them in Scaler, import and deploy them again",
        "pt-BR": "O Scaler só importa a configuração com todos os workflows não implantados: faça Undeploy no Scaler, importe e implante-os novamente",
    },
    "Scaler rechazó la importación ({status}): {detail}": {
        "en-US": "Scaler rejected the import ({status}): {detail}",
        "pt-BR": "O Scaler recusou a importação ({status}): {detail}",
    },

    "Scaler no devolvió las variables de ICM ({status}): {detail}": {
        "en-US": "Scaler didn't return the ICM variables ({status}): {detail}",
        "pt-BR": "O Scaler não retornou as variáveis do ICM ({status}): {detail}",
    },
    "El archivo no es un archivo de variables de entorno de ICM (falta Root)": {
        "en-US": "The file is not an ICM environment variables file (Root is missing)",
        "pt-BR": "O arquivo não é um arquivo de variáveis de ambiente do ICM (falta Root)",
    },
    "Modo de importación inválido": {
        "en-US": "Invalid import mode",
        "pt-BR": "Modo de importação inválido",
    },
    "Variables de entorno importadas en ICM": {
        "en-US": "Environment variables imported into ICM",
        "pt-BR": "Variáveis de ambiente importadas no ICM",
    },
    "Scaler rechazó las variables ({status}): {detail}": {
        "en-US": "Scaler rejected the variables ({status}): {detail}",
        "pt-BR": "O Scaler recusou as variáveis ({status}): {detail}",
    },

    # ── Host address (env_service.py) ──
    "Escribe una IP o un nombre de equipo, sin http:// ni puerto": {
        "en-US": "Enter an IP or a computer name, without http:// or a port",
        "pt-BR": "Digite um IP ou um nome de computador, sem http:// nem porta",
    },
    "Dirección del host guardada": {
        "en-US": "Host address saved",
        "pt-BR": "Endereço do host salvo",
    },
    "Se usará la dirección detectada": {
        "en-US": "The detected address will be used",
        "pt-BR": "Será usado o endereço detectado",
    },

    # ── Settings backup (app.py, env_service.py) ──
    "El archivo no es un respaldo de ajustes del Studio": {
        "en-US": "The file is not a Studio settings backup",
        "pt-BR": "O arquivo não é um backup de configurações do Studio",
    },
    "Ajustes importados": {
        "en-US": "Settings imported",
        "pt-BR": "Configurações importadas",
    },
    "Ajustes importados con errores en algunas secciones": {
        "en-US": "Settings imported with errors in some sections",
        "pt-BR": "Configurações importadas com erros em algumas seções",
    },
    "{imported} demos importadas, {skipped} con datos inválidos omitidas": {
        "en-US": "{imported} demos imported, {skipped} with invalid data skipped",
        "pt-BR": "{imported} demos importadas, {skipped} com dados inválidos ignoradas",
    },
    "{imported} demos importadas": {
        "en-US": "{imported} demos imported",
        "pt-BR": "{imported} demos importadas",
    },

    # ── Inspire version upgrade (env_service.py) ──
    "Este ambiente ya tiene una operación en curso. Espera a que termine.": {
        "en-US": "This environment already has an operation in progress. Wait for it to finish.",
        "pt-BR": "Este ambiente já tem uma operação em andamento. Aguarde até terminar.",
    },
    "El ambiente ya usa la versión {version}": {
        "en-US": "The environment already uses version {version}",
        "pt-BR": "O ambiente já usa a versão {version}",
    },
    "La versión {version} no está publicada para: {missing}": {
        "en-US": "Version {version} is not published for: {missing}",
        "pt-BR": "A versão {version} não está publicada para: {missing}",
    },
    "No se pudieron descargar las imágenes de {version}; el ambiente sigue en {previous}: {detail}": {
        "en-US": "The {version} images couldn't be downloaded; the environment stays on {previous}: {detail}",
        "pt-BR": "Não foi possível baixar as imagens da {version}; o ambiente continua na {previous}: {detail}",
    },
    "Ambiente '{name}' actualizado a {version}. Se aplicará al activarlo.": {
        "en-US": "Environment '{name}' updated to {version}. It applies when you activate it.",
        "pt-BR": "Ambiente '{name}' atualizado para {version}. Será aplicado ao ativá-lo.",
    },
    "Las imágenes de {version} se descargaron, pero los servicios no arrancaron: {detail}": {
        "en-US": "The {version} images were downloaded, but the services didn't start: {detail}",
        "pt-BR": "As imagens da {version} foram baixadas, mas os serviços não iniciaram: {detail}",
    },
    "Ambiente '{name}' actualizado a {version}": {
        "en-US": "Environment '{name}' updated to {version}",
        "pt-BR": "Ambiente '{name}' atualizado para {version}",
    },
    "No se pudo consultar Azure Container Registry": {
        "en-US": "Couldn't query Azure Container Registry",
        "pt-BR": "Não foi possível consultar o Azure Container Registry",
    },
    "Verificando la versión en Azure": {
        "en-US": "Checking the version in Azure",
        "pt-BR": "Verificando a versão no Azure",
    },
    "Descargando las imágenes de Inspire {version} (puede tardar varios minutos)": {
        "en-US": "Downloading the Inspire {version} images (it can take several minutes)",
        "pt-BR": "Baixando as imagens do Inspire {version} (pode levar vários minutos)",
    },
    "Reiniciando los servicios con {version}": {
        "en-US": "Restarting the services with {version}",
        "pt-BR": "Reiniciando os serviços com {version}",
    },

    "Banca en línea configurada": {
        "en-US": "Online banking configured",
        "pt-BR": "Internet banking configurado",
    },
    "Indica el valor del metadato de los estados de cuenta": {
        "en-US": "Enter the value of the statements metadata",
        "pt-BR": "Informe o valor do metadado dos extratos",
    },

    # ── AI document wizard (env_service.py, ai_service.py) ──
    "El modo del asistente es designer o cloud": {
        "en-US": "The wizard mode is designer or cloud",
        "pt-BR": "O modo do assistente é designer ou cloud",
    },
    "La carpeta permitida de Interactive debe tener el formato icm://Interactive/<carpeta>": {
        "en-US": "The Interactive allowed folder must look like icm://Interactive/<folder>",
        "pt-BR": "A pasta permitida do Interactive deve ter o formato icm://Interactive/<pasta>",
    },
    "El ambiente está ocupado: espera a que termine la operación en curso": {
        "en-US": "The environment is busy: wait until the current operation finishes",
        "pt-BR": "O ambiente está ocupado: aguarde a operação em andamento terminar",
    },
    "Ambiente clonado": {
        "en-US": "Environment cloned",
        "pt-BR": "Ambiente clonado",
    },
    "No se pudo detener el ambiente original: {detail}": {
        "en-US": "Couldn't stop the source environment: {detail}",
        "pt-BR": "Não foi possível parar o ambiente original: {detail}",
    },
    "No se pudo copiar el volumen {volume}: {detail}": {
        "en-US": "Couldn't copy the {volume} volume: {detail}",
        "pt-BR": "Não foi possível copiar o volume {volume}: {detail}",
    },
    "Copiando la configuración": {
        "en-US": "Copying the settings",
        "pt-BR": "Copiando as configurações",
    },
    "Deteniendo el ambiente original para copiar sus datos": {
        "en-US": "Stopping the source environment to copy its data",
        "pt-BR": "Parando o ambiente original para copiar seus dados",
    },
    "Copiando datos: {volume}": {
        "en-US": "Copying data: {volume}",
        "pt-BR": "Copiando dados: {volume}",
    },
    "Iniciando de nuevo el ambiente original": {
        "en-US": "Starting the source environment again",
        "pt-BR": "Iniciando novamente o ambiente original",
    },
    "Ambiente exportado": {"en-US": "Environment exported", "pt-BR": "Ambiente exportado"},
    "Ambiente importado": {"en-US": "Environment imported", "pt-BR": "Ambiente importado"},
    "El archivo no es un paquete de ambiente válido": {
        "en-US": "The file isn't a valid environment package",
        "pt-BR": "O arquivo não é um pacote de ambiente válido",
    },
    "El paquete ya no está disponible: expórtalo de nuevo": {
        "en-US": "The package is no longer available: export it again",
        "pt-BR": "O pacote não está mais disponível: exporte-o novamente",
    },
    "No se pudo detener el ambiente: {detail}": {
        "en-US": "Couldn't stop the environment: {detail}",
        "pt-BR": "Não foi possível parar o ambiente: {detail}",
    },
    "No se pudo empacar el volumen {volume}: {detail}": {
        "en-US": "Couldn't pack the {volume} volume: {detail}",
        "pt-BR": "Não foi possível empacotar o volume {volume}: {detail}",
    },
    "No se pudo restaurar el volumen {volume}: {detail}": {
        "en-US": "Couldn't restore the {volume} volume: {detail}",
        "pt-BR": "Não foi possível restaurar o volume {volume}: {detail}",
    },
    "Preparando el paquete": {"en-US": "Preparing the package", "pt-BR": "Preparando o pacote"},
    "Deteniendo el ambiente para leer sus datos": {
        "en-US": "Stopping the environment to read its data",
        "pt-BR": "Parando o ambiente para ler seus dados",
    },
    "Empacando datos: {volume}": {"en-US": "Packing data: {volume}", "pt-BR": "Empacotando dados: {volume}"},
    "Iniciando de nuevo el ambiente": {"en-US": "Starting the environment again", "pt-BR": "Iniciando novamente o ambiente"},
    "Creando el ambiente": {"en-US": "Creating the environment", "pt-BR": "Criando o ambiente"},
    "Restaurando datos: {volume}": {"en-US": "Restoring data: {volume}", "pt-BR": "Restaurando dados: {volume}"},
    "El Studio no está corriendo en un contenedor: actualízalo con docker compose pull": {
        "en-US": "The Studio isn't running in a container: update it with docker compose pull",
        "pt-BR": "O Studio não está rodando em um contêiner: atualize-o com docker compose pull",
    },
    "El contenedor del Studio no tiene montado /var/run/docker.sock": {
        "en-US": "The Studio container doesn't have /var/run/docker.sock mounted",
        "pt-BR": "O contêiner do Studio não tem /var/run/docker.sock montado",
    },
    "No se pudo descargar la imagen nueva: {detail}": {
        "en-US": "Couldn't download the new image: {detail}",
        "pt-BR": "Não foi possível baixar a nova imagem: {detail}",
    },
    "El Studio ya tiene la versión más reciente": {
        "en-US": "The Studio already has the latest version",
        "pt-BR": "O Studio já tem a versão mais recente",
    },
    "No se pudo iniciar la actualización: {detail}": {
        "en-US": "Couldn't start the update: {detail}",
        "pt-BR": "Não foi possível iniciar a atualização: {detail}",
    },
    "Actualizando el Studio: se reiniciará en unos segundos": {
        "en-US": "Updating the Studio: it will restart in a few seconds",
        "pt-BR": "Atualizando o Studio: ele será reiniciado em alguns segundos",
    },
    "La URL de Quadient Cloud debe tener el formato https://<empresa>.quadientcloud.com": {
        "en-US": "The Quadient Cloud URL must look like https://<company>.quadientcloud.com",
        "pt-BR": "A URL do Quadient Cloud deve ter o formato https://<empresa>.quadientcloud.com",
    },
    "Carpeta de Content Author no válida: {folder}": {
        "en-US": "Invalid Content Author folder: {folder}",
        "pt-BR": "Pasta do Content Author inválida: {folder}",
    },
    "Quadient Cloud desconectado": {
        "en-US": "Quadient Cloud disconnected",
        "pt-BR": "Quadient Cloud desconectado",
    },
    "Asistente de documentos con IA configurado": {
        "en-US": "AI document wizard configured",
        "pt-BR": "Assistente de documentos com IA configurado",
    },
    "El modelo de Gemini es un nombre como gemini-2.5-flash, sin espacios": {
        "en-US": "The Gemini model is a name such as gemini-2.5-flash, without spaces",
        "pt-BR": "O modelo do Gemini é um nome como gemini-2.5-flash, sem espaços",
    },
    "La URL del servidor MCP debe empezar con http:// o https://": {
        "en-US": "The MCP server URL must start with http:// or https://",
        "pt-BR": "A URL do servidor MCP deve começar com http:// ou https://",
    },
    "El modelo de Claude es un nombre como sonnet, opus o claude-sonnet-5-5, sin espacios": {
        "en-US": "The Claude model is a name such as sonnet, opus or claude-sonnet-5-5, with no spaces",
        "pt-BR": "O modelo do Claude é um nome como sonnet, opus ou claude-sonnet-5-5, sem espaços",
    },
    "Ese token es de Claude: pégalo en el campo Token de Claude Code, no en el del servidor MCP": {
        "en-US": "That is a Claude token: paste it in the Claude Code token field, not in the MCP server one",
        "pt-BR": "Esse token é do Claude: cole-o no campo Token do Claude Code, não no do servidor MCP",
    },
    "La carpeta de ICM debe empezar con icm://": {
        "en-US": "The ICM folder must start with icm://",
        "pt-BR": "A pasta do ICM deve começar com icm://",
    },
    "Falta la API key de Gemini": {
        "en-US": "The Gemini API key is missing",
        "pt-BR": "Falta a API key do Gemini",
    },
    "Gemini rechazó la API key ({status}): {detail}": {
        "en-US": "Gemini rejected the API key ({status}): {detail}",
        "pt-BR": "O Gemini recusou a API key ({status}): {detail}",
    },
    "La API key es válida, pero el modelo {model} no está disponible para ella": {
        "en-US": "The API key is valid, but the model {model} isn't available to it",
        "pt-BR": "A API key é válida, mas o modelo {model} não está disponível para ela",
    },
    "Gemini conectado con el modelo {model}": {
        "en-US": "Gemini connected with the model {model}",
        "pt-BR": "Gemini conectado com o modelo {model}",
    },
    "Gemini conectado: {count} modelos disponibles": {
        "en-US": "Gemini connected: {count} models available",
        "pt-BR": "Gemini conectado: {count} modelos disponíveis",
    },
    "Falta la URL del servidor MCP": {
        "en-US": "The MCP server URL is missing",
        "pt-BR": "Falta a URL do servidor MCP",
    },
    "El servidor MCP respondió con un error ({status}): {detail}": {
        "en-US": "The MCP server answered with an error ({status}): {detail}",
        "pt-BR": "O servidor MCP respondeu com um erro ({status}): {detail}",
    },
    "No hay conexión con {url}: revisa que Designer esté abierto con el servidor MCP activo": {
        "en-US": "Can't connect to {url}: check that Designer is open with its MCP server enabled",
        "pt-BR": "Sem conexão com {url}: verifique se o Designer está aberto com o servidor MCP ativo",
    },
    "El servidor MCP en {url} no respondió a tiempo": {
        "en-US": "The MCP server at {url} didn't answer in time",
        "pt-BR": "O servidor MCP em {url} não respondeu a tempo",
    },
    "Conectado a {server} {version}, pero no expone herramientas": {
        "en-US": "Connected to {server} {version}, but it exposes no tools",
        "pt-BR": "Conectado a {server} {version}, mas não expõe ferramentas",
    },
    "Conectado a {server} {version}: {count} herramientas": {
        "en-US": "Connected to {server} {version}: {count} tools",
        "pt-BR": "Conectado a {server} {version}: {count} ferramentas",
    },

    "No hubo respuesta de {url}: {detail}": {
        "en-US": "No answer from {url}: {detail}",
        "pt-BR": "Sem resposta de {url}: {detail}",
    },
    "Scaler respondió {status}: {detail}": {
        "en-US": "Scaler answered {status}: {detail}",
        "pt-BR": "O Scaler respondeu {status}: {detail}",
    },
    "El endpoint existe, pero no respondió \"status\": \"ok\" a la prueba: {detail}": {
        "en-US": "The endpoint exists, but didn't answer \"status\": \"ok\" to the test: {detail}",
        "pt-BR": "O endpoint existe, mas não respondeu \"status\": \"ok\" ao teste: {detail}",
    },
    "No hay ningún ambiente activo con Scaler para probar el endpoint": {
        "en-US": "No running environment has Scaler to test the endpoint",
        "pt-BR": "Nenhum ambiente ativo tem Scaler para testar o endpoint",
    },
    "El endpoint respondió correctamente": {
        "en-US": "The endpoint answered correctly",
        "pt-BR": "O endpoint respondeu corretamente",
    },

    # ── Custom demos (env_service.py) ──
    "Demo no encontrada": {
        "en-US": "Demo not found",
        "pt-BR": "Demo não encontrada",
    },
    "El nombre de la demo es obligatorio": {
        "en-US": "The demo name is required",
        "pt-BR": "O nome da demo é obrigatório",
    },
    "Falta el Document ID": {
        "en-US": "The Document ID is missing",
        "pt-BR": "Falta o Document ID",
    },
    "Demo '{name}' guardada": {
        "en-US": "Demo '{name}' saved",
        "pt-BR": "Demo '{name}' salva",
    },
    "Demo '{name}' eliminada": {
        "en-US": "Demo '{name}' deleted",
        "pt-BR": "Demo '{name}' excluída",
    },

    # ── Environments: create / update / delete (env_service.py, app.py) ──
    "Ambiente no encontrado": {
        "en-US": "Environment not found",
        "pt-BR": "Ambiente não encontrado",
    },
    "El nombre del ambiente es obligatorio": {
        "en-US": "The environment name is required",
        "pt-BR": "O nome do ambiente é obrigatório",
    },
    "Identificador de ambiente inválido (solo minúsculas, números, '-' y '_')": {
        "en-US": "Invalid environment ID (lowercase letters, numbers, '-' and '_' only)",
        "pt-BR": "Identificador de ambiente inválido (somente letras minúsculas, números, '-' e '_')",
    },
    "Versión inválida: {version}": {
        "en-US": "Invalid version: {version}",
        "pt-BR": "Versão inválida: {version}",
    },
    "El puerto de Interactive debe ser mayor o igual a 30701 (recibido: {port})": {
        "en-US": "The Interactive port must be 30701 or higher (received: {port})",
        "pt-BR": "A porta do Interactive deve ser maior ou igual a 30701 (recebido: {port})",
    },
    "Conflicto de puertos: los puertos {ports} ya están asignados o en uso en el host. Por favor selecciona otro puerto o déjalo en blanco para auto-asignación.": {
        "en-US": "Port conflict: ports {ports} are already assigned or in use on the host. Choose another port or leave it blank to assign one automatically.",
        "pt-BR": "Conflito de portas: as portas {ports} já estão atribuídas ou em uso no host. Escolha outra porta ou deixe em branco para atribuição automática.",
    },
    "No se pudo copiar el contenido del volumen {volume} a '{path}': {detail}": {
        "en-US": "Couldn't copy the contents of volume {volume} to '{path}': {detail}",
        "pt-BR": "Não foi possível copiar o conteúdo do volume {volume} para '{path}': {detail}",
    },
    "No se pudo recrear el volumen {volume} con la nueva carpeta: {detail}": {
        "en-US": "Couldn't recreate volume {volume} with the new folder: {detail}",
        "pt-BR": "Não foi possível recriar o volume {volume} com a nova pasta: {detail}",
    },
    "Este ambiente no tiene logo": {
        "en-US": "This environment has no logo",
        "pt-BR": "Este ambiente não tem logo",
    },
    "Los colores deben tener el formato #RRGGBB (primario, secundario y terciario)": {
        "en-US": "Colors must use the #RRGGBB format (primary, secondary and tertiary)",
        "pt-BR": "As cores devem usar o formato #RRGGBB (primária, secundária e terciária)",
    },
    "El logo debe ser una imagen PNG, JPG, SVG, WebP o GIF": {
        "en-US": "The logo must be a PNG, JPG, SVG, WebP or GIF image",
        "pt-BR": "O logo deve ser uma imagem PNG, JPG, SVG, WebP ou GIF",
    },
    "El logo es demasiado grande; usa una imagen de menos de 85 KB": {
        "en-US": "The logo is too large; use an image under 85 KB",
        "pt-BR": "O logo é muito grande; use uma imagem com menos de 85 KB",
    },
    "El logo no es una imagen válida": {
        "en-US": "The logo isn't a valid image",
        "pt-BR": "O logo não é uma imagem válida",
    },
    "Puerto de Interactive inválido": {
        "en-US": "Invalid Interactive port",
        "pt-BR": "Porta do Interactive inválida",
    },
    "Ruta de host inválida: {path}": {
        "en-US": "Invalid host path: {path}",
        "pt-BR": "Caminho do host inválido: {path}",
    },
    "Error al inicializar la carpeta en el host '{path}': {detail}": {
        "en-US": "Error initializing the host folder '{path}': {detail}",
        "pt-BR": "Erro ao inicializar a pasta no host '{path}': {detail}",
    },
    "Error al inicializar la carpeta compartida de Scaler en el host '{path}': {detail}": {
        "en-US": "Error initializing the Scaler shared folder on the host '{path}': {detail}",
        "pt-BR": "Erro ao inicializar a pasta compartilhada do Scaler no host '{path}': {detail}",
    },
    "Error al inicializar la carpeta Jobs de Scaler en el host '{path}': {detail}": {
        "en-US": "Error initializing the Scaler Jobs folder on the host '{path}': {detail}",
        "pt-BR": "Erro ao inicializar a pasta Jobs do Scaler no host '{path}': {detail}",
    },
    "Ambiente creado exitosamente": {
        "en-US": "Environment created successfully",
        "pt-BR": "Ambiente criado com sucesso",
    },
    "Ambiente y configuración de servicios actualizados correctamente": {
        "en-US": "Environment and service settings updated successfully",
        "pt-BR": "Ambiente e configuração de serviços atualizados com sucesso",
    },
    "Ambiente eliminado exitosamente": {
        "en-US": "Environment deleted successfully",
        "pt-BR": "Ambiente excluído com sucesso",
    },

    # ── Demo Mode volume ──
    "Demo mode no habilitado": {
        "en-US": "Demo Mode is not enabled",
        "pt-BR": "Demo Mode não habilitado",
    },
    "Directorio demo-mode no encontrado en {path}": {
        "en-US": "demo-mode directory not found at {path}",
        "pt-BR": "Diretório demo-mode não encontrado em {path}",
    },
    "Error al inicializar volumen de demo-mode: {detail}": {
        "en-US": "Error initializing the demo-mode volume: {detail}",
        "pt-BR": "Erro ao inicializar o volume de demo-mode: {detail}",
    },
    "Volumen demo-mode configurado correctamente": {
        "en-US": "demo-mode volume configured successfully",
        "pt-BR": "Volume demo-mode configurado com sucesso",
    },

    # ── Activation: messages and progress labels (env_service.py) ──
    "Este ambiente ya se está activando. Espera a que termine.": {
        "en-US": "This environment is already being activated. Wait for it to finish.",
        "pt-BR": "Este ambiente já está sendo ativado. Aguarde a conclusão.",
    },
    "Aplicando los cambios en los contenedores": {
        "en-US": "Applying the changes to the containers",
        "pt-BR": "Aplicando as alterações nos contêineres",
    },
    "Reiniciando el contenedor de casos de uso: espera unos segundos": {
        "en-US": "Restarting the use cases container: wait a few seconds",
        "pt-BR": "Reiniciando o contêiner de casos de uso: aguarde alguns segundos",
    },
    "Actualizando los casos de uso": {
        "en-US": "Updating the use cases",
        "pt-BR": "Atualizando os casos de uso",
    },
    "Casos de uso actualizados sin reiniciar": {
        "en-US": "Use cases updated without restarting",
        "pt-BR": "Casos de uso atualizados sem reiniciar",
    },
    "Casos de uso actualizados (se reinició su contenedor)": {
        "en-US": "Use cases updated (their container was restarted)",
        "pt-BR": "Casos de uso atualizados (o contêiner foi reiniciado)",
    },
    "Esperando a que el portal de casos de uso arranque": {
        "en-US": "Waiting for the use cases portal to start",
        "pt-BR": "Aguardando o portal de casos de uso iniciar",
    },
    "Guion guardado": {
        "en-US": "Script saved",
        "pt-BR": "Roteiro salvo",
    },
    "Guion inválido": {
        "en-US": "Invalid script",
        "pt-BR": "Roteiro inválido",
    },
    "Enlace inválido en el paso: {step}": {
        "en-US": "Invalid link in the step: {step}",
        "pt-BR": "Link inválido no passo: {step}",
    },
    "ID de usuario inválido": {"en-US": "Invalid user id", "pt-BR": "ID de usuário inválido"},
    "Usuario guardado": {"en-US": "User saved", "pt-BR": "Usuário salvo"},
    "Usuario quitado": {"en-US": "User removed", "pt-BR": "Usuário removido"},
    "Elige al menos un usuario": {"en-US": "Choose at least one user", "pt-BR": "Escolha pelo menos um usuário"},
    "Activa un ambiente que tenga el caso de uso Banca en línea": {
        "en-US": "Start an environment that has the Online banking use case",
        "pt-BR": "Ative um ambiente que tenha o caso de uso Banco on-line",
    },
    "Banca en línea no generó los estados de cuenta: {error}": {
        "en-US": "Online banking did not build the statements: {error}",
        "pt-BR": "O Banco on-line não gerou os extratos: {error}",
    },
    "Listo": {
        "en-US": "Done",
        "pt-BR": "Pronto",
    },
    "La configuración se guardó, pero Docker no pudo aplicar los cambios: {error}": {
        "en-US": "The settings were saved, but Docker could not apply the changes: {error}",
        "pt-BR": "A configuração foi salva, mas o Docker não conseguiu aplicar as alterações: {error}",
    },
    "Preparando activación": {
        "en-US": "Preparing activation",
        "pt-BR": "Preparando a ativação",
    },
    "Liberando recursos de otras demos": {
        "en-US": "Freeing resources from other demos",
        "pt-BR": "Liberando recursos de outras demos",
    },
    "Ruta no válida: escribe una ruta absoluta, como /home/usuario/demos.": {
        "en-US": "Invalid path: type an absolute path, such as /home/user/demos.",
        "pt-BR": "Caminho inválido: digite um caminho absoluto, como /home/usuario/demos.",
    },
    "No se pudo leer la carpeta {path}: {error}": {
        "en-US": "The folder {path} could not be read: {error}",
        "pt-BR": "Não foi possível ler a pasta {path}: {error}",
    },
    "No se pudo leer la carpeta {path}": {
        "en-US": "The folder {path} could not be read",
        "pt-BR": "Não foi possível ler a pasta {path}",
    },
    "Ruta no válida": {"en-US": "Invalid path", "pt-BR": "Caminho inválido"},
    "Nombre de carpeta no válido": {"en-US": "Invalid folder name", "pt-BR": "Nome de pasta inválido"},
    "Ya existe la carpeta {name}": {"en-US": "The folder {name} already exists", "pt-BR": "A pasta {name} já existe"},
    "No se pudo crear la carpeta: {error}": {
        "en-US": "The folder could not be created: {error}",
        "pt-BR": "Não foi possível criar a pasta: {error}",
    },
    "Carpeta creada": {"en-US": "Folder created", "pt-BR": "Pasta criada"},
    "Revisando las imágenes del ambiente": {
        "en-US": "Checking the environment images",
        "pt-BR": "Verificando as imagens do ambiente",
    },
    "Descargando imágenes del ambiente ({count})": {
        "en-US": "Downloading the environment images ({count})",
        "pt-BR": "Baixando as imagens do ambiente ({count})",
    },
    "No se pudieron descargar las imágenes del ambiente. Revisa tu conexión a internet e inténtalo más tarde. Detalle: {detail}": {
        "en-US": "The environment images could not be downloaded. Check your internet connection and try again later. Details: {detail}",
        "pt-BR": "Não foi possível baixar as imagens do ambiente. Verifique sua conexão com a internet e tente novamente mais tarde. Detalhe: {detail}",
    },
    "Iniciando servicios": {
        "en-US": "Starting services",
        "pt-BR": "Iniciando serviços",
    },
    " Ambiente '{name}' activado. Se suspendieron para ahorrar RAM: {others}.": {
        "en-US": " Environment '{name}' activated. Suspended to save RAM: {others}.",
        "pt-BR": " Ambiente '{name}' ativado. Suspensos para economizar RAM: {others}.",
    },
    " Ambiente '{name}' activado.": {
        "en-US": " Environment '{name}' activated.",
        "pt-BR": " Ambiente '{name}' ativado.",
    },
    "Fallo al inicializar el ambiente: {detail}": {
        "en-US": "Failed to initialize the environment: {detail}",
        "pt-BR": "Falha ao inicializar o ambiente: {detail}",
    },
    "Fallo al iniciar el ambiente: {detail}": {
        "en-US": "Failed to start the environment: {detail}",
        "pt-BR": "Falha ao iniciar o ambiente: {detail}",
    },
    "Ambiente ya preparado previamente con éxito.": {
        "en-US": "Environment was already prepared successfully.",
        "pt-BR": "Ambiente já preparado anteriormente com sucesso.",
    },
    "Iniciando PostgreSQL": {
        "en-US": "Starting PostgreSQL",
        "pt-BR": "Iniciando PostgreSQL",
    },
    "Error iniciando PostgreSQL: {detail}": {
        "en-US": "Error starting PostgreSQL: {detail}",
        "pt-BR": "Erro ao iniciar o PostgreSQL: {detail}",
    },
    "PostgreSQL no alcanzó estado saludable a tiempo.": {
        "en-US": "PostgreSQL did not become healthy in time.",
        "pt-BR": "O PostgreSQL não ficou saudável a tempo.",
    },
    "Creando usuario administrador en ICM": {
        "en-US": "Creating administrator user in ICM",
        "pt-BR": "Criando usuário administrador no ICM",
    },
    "Iniciando ICM": {
        "en-US": "Starting ICM",
        "pt-BR": "Iniciando ICM",
    },
    "Error iniciando ICM: {detail}": {
        "en-US": "Error starting ICM: {detail}",
        "pt-BR": "Erro ao iniciar o ICM: {detail}",
    },
    "Asignando permisos en ICM": {
        "en-US": "Assigning permissions in ICM",
        "pt-BR": "Atribuindo permissões no ICM",
    },
    "Error al asignar permisos a usuario 'system' en ICM: {detail}": {
        "en-US": "Error assigning permissions to user 'system' in ICM: {detail}",
        "pt-BR": "Erro ao atribuir permissões ao usuário 'system' no ICM: {detail}",
    },
    "Preparando bases de datos de Scaler (puede tardar varios minutos)": {
        "en-US": "Preparing Scaler databases (this may take several minutes)",
        "pt-BR": "Preparando os bancos de dados do Scaler (pode levar alguns minutos)",
    },
    "Error iniciando scaler-prepare: {detail}": {
        "en-US": "Error starting scaler-prepare: {detail}",
        "pt-BR": "Erro ao iniciar o scaler-prepare: {detail}",
    },
    "scaler-prepare falló con código {code}: {logs}": {
        "en-US": "scaler-prepare failed with code {code}: {logs}",
        "pt-BR": "scaler-prepare falhou com o código {code}: {logs}",
    },
    "scaler-prepare no completó en el tiempo esperado (timeout).": {
        "en-US": "scaler-prepare did not finish in the expected time (timeout).",
        "pt-BR": "scaler-prepare não foi concluído no tempo esperado (timeout).",
    },
    "Ambiente inicializado correctamente": {
        "en-US": "Environment initialized successfully",
        "pt-BR": "Ambiente inicializado com sucesso",
    },

    # ── Docker: engine, containers, compose, volumes (docker_service.py, app.py) ──
    "Docker Engine {version} conectado": {
        "en-US": "Docker Engine {version} connected",
        "pt-BR": "Docker Engine {version} conectado",
    },
    "No se pudo conectar al daemon de Docker: {detail}": {
        "en-US": "Could not connect to the Docker daemon: {detail}",
        "pt-BR": "Não foi possível conectar ao daemon do Docker: {detail}",
    },
    "Comando excedió el tiempo límite (timeout)": {
        "en-US": "Command exceeded the time limit (timeout)",
        "pt-BR": "O comando excedeu o tempo limite (timeout)",
    },
    "Acción inválida: {action}": {
        "en-US": "Invalid action: {action}",
        "pt-BR": "Ação inválida: {action}",
    },
    "Contenedor {action} completado": {
        "en-US": "Container {action} completed",
        "pt-BR": "Contêiner {action} concluído",
    },
    "Servicios iniciados correctamente": {
        "en-US": "Services started successfully",
        "pt-BR": "Serviços iniciados com sucesso",
    },
    "Ambiente detenido correctamente": {
        "en-US": "Environment stopped successfully",
        "pt-BR": "Ambiente parado com sucesso",
    },
    "Ambiente eliminado correctamente": {
        "en-US": "Environment removed successfully",
        "pt-BR": "Ambiente removido com sucesso",
    },
    "Faltan credenciales del registro (registro, usuario o contraseña)": {
        "en-US": "Registry credentials are missing (registry, username or password)",
        "pt-BR": "Faltam credenciais do registro (registro, usuário ou senha)",
    },
    "Inicio de sesión exitoso en el registro": {
        "en-US": "Signed in to the registry successfully",
        "pt-BR": "Login no registro realizado com sucesso",
    },
    "Parámetro 'tail' inválido": {
        "en-US": "Invalid 'tail' parameter",
        "pt-BR": "Parâmetro 'tail' inválido",
    },
    "Nombre de volumen inválido": {
        "en-US": "Invalid volume name",
        "pt-BR": "Nome de volume inválido",
    },
    "El volumen '{volume}' es crítico del sistema Studio y está protegido contra eliminación.": {
        "en-US": "Volume '{volume}' is critical to the Studio system and is protected from deletion.",
        "pt-BR": "O volume '{volume}' é essencial para o sistema Studio e está protegido contra exclusão.",
    },
    "El volumen está en uso por contenedores activos ({containers}). Pausa o elimina el ambiente primero.": {
        "en-US": "The volume is in use by running containers ({containers}). Pause or delete the environment first.",
        "pt-BR": "O volume está em uso por contêineres ativos ({containers}). Pause ou exclua o ambiente primeiro.",
    },
    "Volumen '{volume}' eliminado exitosamente": {
        "en-US": "Volume '{volume}' deleted successfully",
        "pt-BR": "Volume '{volume}' excluído com sucesso",
    },
    "No se pudo eliminar el volumen": {
        "en-US": "The volume could not be deleted",
        "pt-BR": "Não foi possível excluir o volume",
    },
    "Error al eliminar volumen: {detail}": {
        "en-US": "Error deleting volume: {detail}",
        "pt-BR": "Erro ao excluir o volume: {detail}",
    },

    # ── Environment volume components ("component" field, env_service.get_environment_volumes) ──
    "Bases de Datos (PostgreSQL)": {
        "en-US": "Databases (PostgreSQL)",
        "pt-BR": "Bancos de dados (PostgreSQL)",
    },
    "Paquetes y Repositorio (Inspire ICM)": {
        "en-US": "Packages and Repository (Inspire ICM)",
        "pt-BR": "Pacotes e Repositório (Inspire ICM)",
    },
    "Almacén de Archivos (Interactive)": {
        "en-US": "File Store (Interactive)",
        "pt-BR": "Armazenamento de Arquivos (Interactive)",
    },
    "Usuarios y Avatares (Demo Mode)": {
        "en-US": "Users and Avatars (Demo Mode)",
        "pt-BR": "Usuários e Avatares (Demo Mode)",
    },
    "Carpeta Compartida Host ↔ Scaler (/sharedfolder)": {
        "en-US": "Host ↔ Scaler Shared Folder (/sharedfolder)",
        "pt-BR": "Pasta Compartilhada Host ↔ Scaler (/sharedfolder)",
    },
    "Directorio de Trabajos Scaler (/opt/scalerSharedFolder)": {
        "en-US": "Scaler Jobs Directory (/opt/scalerSharedFolder)",
        "pt-BR": "Diretório de Jobs do Scaler (/opt/scalerSharedFolder)",
    },
    "Archivos Servidor FTP (/home/vsftpd/system)": {
        "en-US": "FTP Server Files (/home/vsftpd/system)",
        "pt-BR": "Arquivos do Servidor FTP (/home/vsftpd/system)",
    },
}


def resolve_lang(header_value: Optional[str], accept_language: Optional[str] = None) -> str:
    for candidate in [header_value] + [part.split(";")[0] for part in (accept_language or "").split(",")]:
        if not candidate:
            continue
        c = candidate.strip().lower()
        for lang in SUPPORTED_LANGS:
            if lang.lower() == c or lang[:2].lower() == c[:2]:
                return lang
    return SOURCE_LANG


def _compile(template: str) -> Tuple[re.Pattern, List[str]]:
    names: List[str] = []
    pattern = ""
    for literal, name in re.findall(r"([^{]*)(?:\{(\w+)\})?", template):
        pattern += re.escape(literal)
        if name:
            names.append(name)
            pattern += f"(?P<{name}>.+?)"
    return re.compile(f"^{pattern}$", re.DOTALL), names


_EXACT = {k: v for k, v in CATALOG.items() if "{" not in k}
_PATTERNS = [(_compile(k)[0], v) for k, v in CATALOG.items() if "{" in k]


def localize(text: Any, lang: str) -> Any:
    if lang == SOURCE_LANG or not isinstance(text, str) or not text:
        return text
    entry = _EXACT.get(text)
    if entry:
        return entry.get(lang, text)
    for pattern, translations in _PATTERNS:
        m = pattern.match(text)
        if m and lang in translations:
            # Captured values may themselves be catalogued messages (e.g. a nested error)
            values = {k: localize(v, lang) for k, v in m.groupdict().items()}
            return translations[lang].format(**values)
    return text


def localize_payload(data: Any, lang: str) -> Any:
    if lang == SOURCE_LANG:
        return data
    if isinstance(data, dict):
        return {k: (localize(v, lang) if k in LOCALIZED_KEYS and isinstance(v, str) else localize_payload(v, lang))
                for k, v in data.items()}
    if isinstance(data, list):
        return [localize_payload(v, lang) for v in data]
    return data
