"""Framework-free WebAuthn ceremony page for localhost development verification."""


def passkey_diagnostic_html() -> str:
    """Return a page that keeps credentials in memory and sends them only in auth headers."""
    return r"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>Household Agent Passkey Diagnostic</title>
<style>body{font:16px system-ui;max-width:54rem;margin:2rem auto;padding:0 1rem}input,button{
font:inherit;margin:.3rem;padding:.5rem}input{width:32rem;max-width:90%}pre{white-space:pre-wrap;
background:#eee;padding:1rem}</style>
<h1>Passkey diagnostic</h1>
<p>Development only. The bearer token remains in this page's memory; it is never placed in a URL
or browser storage. Use <code>http://localhost:8787</code> because WebAuthn requires a secure
context and permits HTTP only for loopback development.</p>
<p><input id="token" type="password" autocomplete="off" placeholder="Bearer token"></p>
<p><input id="label" value="Local platform passkey" maxlength="100"></p>
<button id="register">Register passkey</button>
<hr><p><input id="confirmation" placeholder="Confirmation UUID"></p>
<p><input id="hash" placeholder="64-character action hash"></p>
<button id="approve">Approve exact confirmation</button><pre id="output">Ready.</pre>
<script>
const out=document.querySelector('#output'), token=()=>document.querySelector('#token').value;
const b64buf=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')+
'='.repeat((4-s.length%4)%4)),c=>c.charCodeAt(0));
const buf64=b=>{let s='';for(const c of new Uint8Array(b))s+=String.fromCharCode(c);
return btoa(s).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'')};
const headers=()=>({'authorization':'Bearer '+token(),'content-type':'application/json'});
const request=async(url,body)=>{const r=await fetch(url,{method:'POST',headers:headers(),
body:JSON.stringify(body)}),j=await r.json();if(!r.ok)throw Error(JSON.stringify(j));return j};
const creation=o=>{o.challenge=b64buf(o.challenge);o.user.id=b64buf(o.user.id);
for(const c of o.excludeCredentials||[])c.id=b64buf(c.id);return o};
const assertion=o=>{o.challenge=b64buf(o.challenge);
for(const c of o.allowCredentials||[])c.id=b64buf(c.id);return o};
const registrationJSON=c=>({id:c.id,rawId:buf64(c.rawId),type:c.type,
authenticatorAttachment:c.authenticatorAttachment,response:{clientDataJSON:buf64(
c.response.clientDataJSON),attestationObject:buf64(c.response.attestationObject),
transports:c.response.getTransports?c.response.getTransports():[]}});
const authenticationJSON=c=>({id:c.id,rawId:buf64(c.rawId),type:c.type,
authenticatorAttachment:c.authenticatorAttachment,response:{clientDataJSON:buf64(
c.response.clientDataJSON),authenticatorData:buf64(c.response.authenticatorData),
signature:buf64(c.response.signature),userHandle:c.response.userHandle?buf64(
c.response.userHandle):null}});
document.querySelector('#register').onclick=async()=>{try{const label=document.querySelector(
'#label').value,start=await request('/api/v1/auth/passkeys/registration/options',{
origin:location.origin,label}),credential=await navigator.credentials.create({publicKey:creation(
start.public_key)}),done=await request('/api/v1/auth/passkeys/registration/verify',{
ceremony_id:start.ceremony_id,label,credential:registrationJSON(credential)});out.textContent=
JSON.stringify(done,null,2)}catch(e){out.textContent=String(e)}};
document.querySelector('#approve').onclick=async()=>{try{const id=document.querySelector(
'#confirmation').value,action_hash=document.querySelector('#hash').value,start=await request(
'/api/v1/confirmations/'+id+'/passkey/options',{origin:location.origin,action_hash}),credential=
await navigator.credentials.get({publicKey:assertion(start.public_key)}),done=await request(
'/api/v1/confirmations/'+id+'/passkey/verify',{ceremony_id:start.ceremony_id,action_hash,
credential:authenticationJSON(credential)});out.textContent=JSON.stringify(done,null,2)}catch(e){
out.textContent=String(e)}};</script></html>"""
