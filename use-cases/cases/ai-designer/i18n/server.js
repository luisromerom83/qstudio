/**
 * Server messages of the ai-designer case in en-US / pt-BR (Spanish is the source text).
 * Loaded by server.js and applied by shared/i18n-server.js.
 */
const CATALOG = {
  'Describe el documento.': {
    'en-US': 'Describe the document.',
    'pt-BR': 'Descreva o documento.'
  },
  'Falta el token de Claude en la configuración del Studio.': {
    'en-US': 'The Claude token is missing from the Studio settings.',
    'pt-BR': 'Falta o token do Claude nas configurações do Studio.'
  },
  'Falta la URL del servidor MCP de Designer en la configuración del Studio.': {
    'en-US': 'The Designer MCP server URL is missing from the Studio settings.',
    'pt-BR': 'Falta a URL do servidor MCP do Designer nas configurações do Studio.'
  },
  'Claude no devolvió un JSON válido: {detail}': {
    'en-US': 'Claude did not return valid JSON: {detail}',
    'pt-BR': 'O Claude não retornou um JSON válido: {detail}'
  },
  'El nombre del archivo solo admite minúsculas, números, guiones y guiones bajos.': {
    'en-US': 'The file name may only contain lowercase letters, numbers, hyphens and underscores.',
    'pt-BR': 'O nome do arquivo só aceita letras minúsculas, números, hifens e sublinhados.'
  },
  'Designer ya está trabajando en otro documento; espera a que termine.': {
    'en-US': 'Designer is already working on another document; wait for it to finish.',
    'pt-BR': 'O Designer já está trabalhando em outro documento; aguarde até terminar.'
  },
  'El WFD debe estar en {folder}.': {
    'en-US': 'The WFD must be in {folder}.',
    'pt-BR': 'O WFD deve estar em {folder}.'
  },
  'Describe los cambios.': {
    'en-US': 'Describe the changes.',
    'pt-BR': 'Descreva as mudanças.'
  },
  'No existe {name}.wfd en {folder}.': {
    'en-US': '{name}.wfd does not exist in {folder}.',
    'pt-BR': '{name}.wfd não existe em {folder}.'
  },
  'Los datos de muestra deben ser un objeto JSON.': {
    'en-US': 'The sample data must be a JSON object.',
    'pt-BR': 'Os dados de exemplo devem ser um objeto JSON.'
  },
  'Designer ya está construyendo otro documento; espera a que termine.': {
    'en-US': 'Designer is already building another document; wait for it to finish.',
    'pt-BR': 'O Designer já está construindo outro documento; aguarde até terminar.'
  },
  'Ya existe {name}.wfd en {folder}; usa otro nombre.': {
    'en-US': '{name}.wfd already exists in {folder}; use another name.',
    'pt-BR': '{name}.wfd já existe em {folder}; use outro nome.'
  },
  'No se pudo conectar con Designer ({url}): {detail}': {
    'en-US': 'Could not connect to Designer ({url}): {detail}',
    'pt-BR': 'Não foi possível conectar ao Designer ({url}): {detail}'
  },
  'Designer tiene acceso a {folder} en ICM': {
    'en-US': 'Designer can access {folder} in ICM',
    'pt-BR': 'O Designer tem acesso a {folder} no ICM'
  },
  'Designer no puede leer {folder} en ICM. Inicia sesión en ICM desde Designer (File › Inspire Content Manager › Login to ICM) y revisa que la carpeta exista. Detalle: {detail}': {
    'en-US': 'Designer cannot read {folder} in ICM. Log in to ICM from Designer (File › Inspire Content Manager › Login to ICM) and check that the folder exists. Detail: {detail}',
    'pt-BR': 'O Designer não consegue ler {folder} no ICM. Faça login no ICM pelo Designer (File › Inspire Content Manager › Login to ICM) e verifique se a pasta existe. Detalhe: {detail}'
  },
  'La construcción ya no existe.': {
    'en-US': 'That build no longer exists.',
    'pt-BR': 'Essa construção não existe mais.'
  },
  'No hay una construcción en curso.': {
    'en-US': 'There is no build in progress.',
    'pt-BR': 'Não há nenhuma construção em andamento.'
  },
  'El WFD debe estar en {folder}.': {
    'en-US': 'The WFD must be in {folder}.',
    'pt-BR': 'O WFD deve estar em {folder}.'
  },
  'Falta el endpoint de Scaler que genera el PDF en la configuración del Studio.': {
    'en-US': 'The Scaler endpoint that produces the PDF is missing from the Studio settings.',
    'pt-BR': 'Falta o endpoint do Scaler que gera o PDF nas configurações do Studio.'
  },
  'No hubo respuesta de Scaler ({url}): {detail}': {
    'en-US': 'Scaler did not answer ({url}): {detail}',
    'pt-BR': 'O Scaler não respondeu ({url}): {detail}'
  },
  'Scaler no generó el PDF ({status}): {detail}': {
    'en-US': 'Scaler did not produce the PDF ({status}): {detail}',
    'pt-BR': 'O Scaler não gerou o PDF ({status}): {detail}'
  },
  'Construcción cancelada.': {
    'en-US': 'Build cancelled.',
    'pt-BR': 'Construção cancelada.'
  }
};

module.exports = { CATALOG,
  "Falta el endpoint de Scaler que genera el PDF: configúralo en Conexiones › Scaler.": {
    'en-US': "The Scaler endpoint that produces the PDF is missing: set it in Connections › Scaler.",
    'pt-BR': "Falta o endpoint do Scaler que gera o PDF: configure-o em Conexões › Scaler."
  },
  "El endpoint de Scaler es una ruta como /rest/api/submit-job/mcp o una URL completa con http://": {
    'en-US': "The Scaler endpoint is a path such as /rest/api/submit-job/mcp or a full URL with http://",
    'pt-BR': "O endpoint do Scaler é um caminho como /rest/api/submit-job/mcp ou uma URL completa com http://"
  },
  "Indica el usuario de Scaler para su contraseña.": {
    'en-US': "Enter the Scaler user for that password.",
    'pt-BR': "Informe o usuário do Scaler para essa senha."
  },
  "No se pudo guardar la configuración: {detail}": {
    'en-US': "Could not save the settings: {detail}",
    'pt-BR': "Não foi possível salvar a configuração: {detail}"
  },
  "Endpoint de Scaler guardado.": {
    'en-US': "Scaler endpoint saved.",
    'pt-BR': "Endpoint do Scaler salvo."
  },
  "Scaler respondió {status}: {detail}": {
    'en-US': "Scaler answered {status}: {detail}",
    'pt-BR': "O Scaler respondeu {status}: {detail}"
  },
  "El endpoint existe, pero no respondió \"status\": \"ok\" a la prueba: {detail}": {
    'en-US': "The endpoint exists, but it did not answer \"status\": \"ok\" to the test: {detail}",
    'pt-BR': "O endpoint existe, mas não respondeu \"status\": \"ok\" ao teste: {detail}"
  },
  "El endpoint respondió correctamente.": {
    'en-US': "The endpoint answered correctly.",
    'pt-BR': "O endpoint respondeu corretamente."
  },
  "Ese formulario ya no está en la librería.": {
    'en-US': "That form is no longer in the library.",
    'pt-BR': "Esse formulário não está mais na biblioteca."
  },
  "No se pudo guardar el formulario: {detail}": {
    'en-US': "Could not save the form: {detail}",
    'pt-BR': "Não foi possível salvar o formulário: {detail}"
  },
  "Formulario eliminado.": {
    'en-US': "Form deleted.",
    'pt-BR': "Formulário excluído."
  }
};
