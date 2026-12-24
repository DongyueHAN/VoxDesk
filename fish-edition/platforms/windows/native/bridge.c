// Keep the SDK's version-specific aggregate layouts on the C side.
#include <sherpa-onnx/c-api/c-api.h>

const SherpaOnnxOfflineTts *xz_open(const char *const *files) {
  SherpaOnnxOfflineTtsConfig cfg = {0};
  cfg.model.num_threads = 4;
  cfg.model.provider = "cpu";
  cfg.max_num_sentences = 1;
  cfg.silence_scale = 0.2f;
  cfg.model.zipvoice = (SherpaOnnxOfflineTtsZipvoiceModelConfig){
      .tokens=files[0], .encoder=files[1], .decoder=files[2],
      .vocoder=files[3], .lexicon=files[4], .feat_scale=0.1f,
      .t_shift=0.5f, .target_rms=0.1f, .guidance_scale=1.f};
  return SherpaOnnxCreateOfflineTts(&cfg);
}

int xz_say(const SherpaOnnxOfflineTts *engine, const char *text,
           const char *transcript, const float *samples, int length,
           float speed, int steps, int phrase,
           SherpaOnnxGeneratedAudioProgressCallbackWithArg emit, void *context) {
  SherpaOnnxGenerationConfig cfg = {0};
  cfg.reference_audio = samples;
  cfg.reference_audio_len = length;
  cfg.reference_sample_rate = 24000;
  cfg.reference_text = transcript;
  cfg.silence_scale = 0.2f;
  cfg.speed = speed;
  cfg.num_steps = steps;
  cfg.extra = phrase ? "{\"min_words_in_sentence\":18}" : "{}";
  const SherpaOnnxGeneratedAudio *audio =
      SherpaOnnxOfflineTtsGenerateWithConfig(engine, text, &cfg, emit, context);
  if (!audio) return 0;
  int ok = audio->sample_rate == 24000 && audio->n > 0;
  SherpaOnnxDestroyOfflineTtsGeneratedAudio(audio);
  return ok;
}

#ifdef XZ_EARS
#include <onnxruntime_c_api.h>
#include <stdlib.h>
#include <string.h>

const SherpaOnnxOfflineRecognizer *xz_sense(const char *tokens, const char *model) {
  SherpaOnnxOfflineRecognizerConfig c = {0};
  c.feat_config.sample_rate = 16000;
  c.feat_config.feature_dim = 80;
  c.model_config.tokens = tokens;
  c.model_config.sense_voice.model = model;
  c.model_config.sense_voice.language = "auto";
  c.model_config.sense_voice.use_itn = 0;
  c.model_config.num_threads = 2;
  c.model_config.provider = "cpu";
  c.decoding_method = "greedy_search";
  return SherpaOnnxCreateOfflineRecognizer(&c);
}

const char *xz_transcribe(const SherpaOnnxOfflineRecognizer *rec,
                          const float *samples, int n) {
  const SherpaOnnxOfflineStream *s = SherpaOnnxCreateOfflineStream(rec);
  if (!s) return NULL;
  SherpaOnnxAcceptWaveformOffline(s, 16000, samples, n);
  SherpaOnnxDecodeOfflineStream(rec, s);
  const char *json = SherpaOnnxGetOfflineStreamResultAsJson(s);
  SherpaOnnxDestroyOfflineStream(s);
  return json;
}

const SherpaOnnxOnlineRecognizer *xz_rec(const char *const *files) {
  SherpaOnnxOnlineRecognizerConfig c = {0};
  c.feat_config.sample_rate = 16000;
  c.feat_config.feature_dim = 80;
  c.model_config.tokens = files[0];
  c.model_config.paraformer.encoder = files[1];
  c.model_config.paraformer.decoder = files[2];
  c.model_config.num_threads = 2;
  c.model_config.provider = "cpu";
  c.decoding_method = "greedy_search";
  return SherpaOnnxCreateOnlineRecognizer(&c);
}

const SherpaOnnxKeywordSpotter *xz_spot(const char *const *files) {
  SherpaOnnxKeywordSpotterConfig c = {0};
  c.feat_config.sample_rate = 16000;
  c.feat_config.feature_dim = 80;
  c.model_config.tokens = files[0];
  c.model_config.transducer.encoder = files[1];
  c.model_config.transducer.decoder = files[2];
  c.model_config.transducer.joiner = files[3];
  c.keywords_file = files[4];
  c.model_config.num_threads = 1;
  c.model_config.provider = "cpu";
  // Keep competing phonetic paths through both repetitions without lowering confidence.
  c.max_active_paths = 16;
  c.keywords_score = 1.2f;
  c.keywords_threshold = 0.28f;
  c.num_trailing_blanks = 1;
  return SherpaOnnxCreateKeywordSpotter(&c);
}

// Getting the result consumes the hit. Read both timestamps in this call.
int xz_hit(const SherpaOnnxKeywordSpotter *k, const SherpaOnnxOnlineStream *s,
           float *bounds) {
  const SherpaOnnxKeywordResult *r = SherpaOnnxGetKeywordResult(k, s);
  if (!r) return -1;
  int hit = r->keyword && !strcmp(r->keyword, "小紫小紫");
  if (hit && r->timestamps && r->count > 0) {
    bounds[0] = r->timestamps[0];
    bounds[1] = r->timestamps[r->count-1];
  }
  SherpaOnnxDestroyKeywordResult(r);
  return hit;
}

// Silero recurrent tensors live for the session. Preallocated outputs also
// make ORT check the output shape and element type before we use them.
typedef struct {
  const OrtApi *api;
  OrtEnv *env;
  OrtSession *session;
  OrtValue *inputs[3], *outputs[2];
  size_t count;
  float audio[576], state[256], next[256], probability;
  int64_t rate;
} XzVad;

void xz_free_vad(XzVad *v) {
  const OrtApi *a = v->api;
  for (int i = 0; i < 3; i++) a->ReleaseValue(v->inputs[i]);
  for (int i = 0; i < 2; i++) a->ReleaseValue(v->outputs[i]);
  a->ReleaseSession(v->session);
  a->ReleaseEnv(v->env);
  free(v);
}

#define CHECK(call) do { OrtStatus *err = a->call; if (err) { \
  a->ReleaseStatus(err); goto fail; } } while (0)

// OrtApi::CreateSession takes a UTF-16 model path on Windows.
XzVad *xz_vad(const ORTCHAR_T *file) {
  const OrtApi *a = OrtGetApiBase()->GetApi(ORT_API_VERSION);
  if (!a) return NULL;
  XzVad *v = calloc(1, sizeof(*v));
  if (!v) return NULL;
  v->api = a;
  v->rate = 16000;
  OrtSessionOptions *opts = NULL;
  OrtMemoryInfo *mem = NULL;
  CHECK(CreateEnv(ORT_LOGGING_LEVEL_ERROR, "vad", &v->env));
  CHECK(DisableTelemetryEvents(v->env));
  CHECK(CreateSessionOptions(&opts));
  CHECK(SetIntraOpNumThreads(opts, 1));
  CHECK(SetInterOpNumThreads(opts, 1));
  CHECK(CreateSession(v->env, file, opts, &v->session));
  CHECK(SessionGetInputCount(v->session, &v->count));
  if (v->count != 2 && v->count != 3) goto fail;
  CHECK(CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &mem));
  const int64_t audio[] = {1,576}, state[] = {2,1,128}, prob[] = {1,1};
#define TENSOR(data, dims, slot) CHECK(CreateTensorWithDataAsOrtValue(mem, \
    v->data, sizeof(v->data), dims, sizeof(dims)/sizeof(int64_t), \
    ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &v->slot))
  TENSOR(audio, audio, inputs[0]);
  TENSOR(state, state, inputs[1]);
  if (v->count == 3)
    CHECK(CreateTensorWithDataAsOrtValue(mem, &v->rate, sizeof(v->rate), NULL, 0,
          ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64, &v->inputs[2]));
  CHECK(CreateTensorWithDataAsOrtValue(mem, &v->probability, sizeof(float),
        prob, 2, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &v->outputs[0]));
  TENSOR(next, state, outputs[1]);
#undef TENSOR
  a->ReleaseMemoryInfo(mem);
  a->ReleaseSessionOptions(opts);
  return v;
fail:
  a->ReleaseMemoryInfo(mem);
  a->ReleaseSessionOptions(opts);
  xz_free_vad(v);
  return NULL;
}

// Each endpoint closes an utterance. Do not let previous speech bias the next onset.
void xz_reset_vad(XzVad *v) {
  memset(v->state, 0, sizeof(v->state));
  memset(v->audio, 0, sizeof(v->audio));
}

float xz_probability(XzVad *v, const float *frame) {
  const OrtApi *a = v->api;
  const char *in[] = {"input", "state", "sr"}, *out[] = {"output", "stateN"};
  memcpy(v->audio+64, frame, 512*sizeof(float));
  CHECK(Run(v->session, NULL, in, (const OrtValue *const *)v->inputs,
            v->count, out, 2, v->outputs));
  memcpy(v->audio, frame+448, 64*sizeof(float));
  memcpy(v->state, v->next, sizeof(v->state));
  return v->probability;
fail:
  return -1;
}
#undef CHECK
#endif
