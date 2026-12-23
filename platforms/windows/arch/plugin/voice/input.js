/* Mono 16 kHz PCM, preserving a restart barrier for bundled wake sounds. */
class VoxInput extends AudioWorkletProcessor {
  constructor(){
    super();
    this.ratio=sampleRate/16000;
    this.paused=false;this.token=0;
    // A box average is not a low-pass steep enough for 44.1/48 kHz capture:
    // frequencies above 8 kHz can otherwise fold deeply into the ASR band.
    // Use a causal linear-phase Hann FIR before the existing rate converter.
    // One millisecond of history to each side of its centre (cap for rare
    // rates above 192 kHz). No extra render block or device buffer.
    this.radius=this.ratio>1?Math.min(192,Math.ceil(sampleRate*.001)):0;
    this.taps=new Float32Array(this.radius+1);
    const band=2*7000/sampleRate;
    let gain=0;
    for(let d=0;d<=this.radius;d++){
      const w=d===0?band:Math.sin(Math.PI*band*d)/(Math.PI*d)*(.5+.5*Math.cos(Math.PI*d/this.radius));
      this.taps[d]=w;gain+=d===0?w:2*w;
    }
    for(let d=0;d<=this.radius;d++)this.taps[d]/=gain;
    // Duplicate the short ring so the symmetric dot product has contiguous
    // reads (no allocation or modulo within its inner loop).
    this.span=2*this.radius+1;
    this.history=new Float32Array(2*this.span);
    this.reset();
    this.port.onmessage=({data:m})=>{
      if(!Number.isSafeInteger(m?.id)||m.id<1||m.id<this.token)return;
      if(m.t==='cue-pause'&&m.id>this.token){
        this.token=m.id;this.paused=true;this.reset();
      }else if(m.t==='cue-resume'&&m.id===this.token&&this.paused){
        // Discard the old partial frame and FIR tail before releasing input.
        // FIFO ordering puts cue-resumed before fresh audio on this port.
        this.reset();this.paused=false;
        this.port.postMessage({t:'cue-resumed',id:m.id});
      }
    };
  }
  reset(){
    this.remaining=this.ratio;this.sum=0;
    this.frame=new Int16Array(512);this.used=0;
    this.cursor=0;this.history.fill(0);
  }
  process(inputs){
    if(this.paused)return true;
    const input=inputs[0];
    if(!input?.length||!input[0]?.length)return true;
    const {radius,span,history,taps}=this;
    let cursor=this.cursor;
    for(let n=0;n<input[0].length;n++){
      let sample=0;
      for(const channel of input){
        const value=channel[n];
        if(Number.isFinite(value))sample+=value;
      }
      sample/=input.length;
      if(radius){
        history[cursor]=history[cursor+span]=sample;
        const center=cursor+1+radius;
        let filtered=taps[0]*history[center];
        for(let d=1;d<=radius;d++)filtered+=taps[d]*(history[center-d]+history[center+d]);
        sample=filtered;
        if(++cursor===span)cursor=0;
      }
      let left=1;
      while(left+1e-9>=this.remaining){
        this.sum+=sample*this.remaining;
        left=Math.max(0,left-this.remaining);
        const x=Math.max(-1,Math.min(1,this.sum/this.ratio));
        this.frame[this.used++]=Math.round(x*(x<0?32768:32767));
        this.remaining=this.ratio;this.sum=0;
        if(this.used===512){
          this.port.postMessage(this.frame.buffer,[this.frame.buffer]);
          this.frame=new Int16Array(512);this.used=0;
        }
      }
      this.remaining-=left;this.sum+=left*sample;
    }
    this.cursor=cursor;
    return true;
  }
}
registerProcessor('vox-purple-capture',VoxInput);
