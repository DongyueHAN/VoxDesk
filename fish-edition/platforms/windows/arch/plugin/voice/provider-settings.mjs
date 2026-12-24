export function providerSettings(own,localTest){
  const genericKey=localTest?'':own('PURPLE_MODEL_KEY'),deepseekKey=localTest?'':own('DEEPSEEK_API_KEY');
  const fallbackUrl=(genericKey||deepseekKey)?'https://api.deepseek.com':'';
  const raw=localTest?'':own('PURPLE_MODEL_URL')||fallbackUrl;
  let endpoint;
  try{
    const u=new URL(raw);
    const local=['127.0.0.1','localhost','[::1]'].includes(u.hostname);
    if(u.username||u.password||u.hash||u.search||(!local&&u.protocol!=='https:')||!['https:','http:'].includes(u.protocol))throw Error();
    const prefix=u.pathname.replace(/\/+$/,'');
    u.pathname=prefix.endsWith('/chat/completions')?prefix:prefix+'/chat/completions';
    endpoint=u;
  }catch{}
  const deepseek=endpoint?.origin==='https://api.deepseek.com';
  const key=genericKey||(deepseek?deepseekKey:'');
  const model=localTest?'本机规则测试（非大模型）':own('PURPLE_MODEL')||(deepseek?'deepseek-flash':'');
  return {endpoint,key,model,deepseek};
}
