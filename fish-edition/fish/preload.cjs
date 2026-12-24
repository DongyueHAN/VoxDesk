const {ipcRenderer,contextBridge}=require('electron');
contextBridge.exposeInMainWorld('companion',{
  send:(key,value)=>ipcRenderer.send('pet',key,value),
  on:fn=>ipcRenderer.on('update',(_,data)=>fn(data))
});
