// Only the local ASR/TTS dependency paths are forwarded. No model credentials
// or local-rule reply engine are part of the main build's media configuration.
import {settings} from '../voice/settings.mjs';
const allowed=['PURPLE_TTS_ENGINE','PURPLE_VOX_CACHE','PURPLE_ASR_PYTHON','PURPLE_ASR_MODEL','PURPLE_VAD_MODEL',
  'PURPLE_TTS_PYTHON','PURPLE_TTS_MODEL','PURPLE_TTS_REFERENCE','PURPLE_TTS_REFERENCE_TEXT','PURPLE_HISTORY_DIR'];
export function localMediaConfig(env=process.env){
  return settings(Object.fromEntries(allowed.flatMap(key=>env[key]?[[key,env[key]]]:[])),{localTest:true});
}
