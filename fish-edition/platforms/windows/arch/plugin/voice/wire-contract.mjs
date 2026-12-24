// Host-to-renderer wire format only. Engine adapters can use different rates/protocols.
export const wire=Object.freeze({version:1,rateHz:24000,pcmEncoding:'s16le',channels:1,bytesPerSample:2,
  legacyHeaderBytes:4,headerBytes:8,maxPcmBytes:9600,frameMilliseconds:200,
  playbackLeadMs:12000,legacyPlaybackLeadMs:45000});
export const wireEpoch=value=>typeof value==='string'&&/^[a-f0-9-]{36}$/u.test(value);
export function writePcmHeader(buffer, turn, playbackId){
  if(!Number.isSafeInteger(turn)||turn<1||turn>0xffffffff||
     playbackId!==null&&(!Number.isSafeInteger(playbackId)||playbackId<1||playbackId>0xffffffff))
    throw Error('invalid-pcm-identity');
  buffer.writeUInt32BE(turn,0);
  if(playbackId!==null)buffer.writeUInt32BE(playbackId,4);
}
