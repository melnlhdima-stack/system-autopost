// Network-only: never cache authenticated CRM pages, customer data or API responses.
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  if (url.origin === self.location.origin && url.pathname.startsWith('/crm/')) {
    event.respondWith(fetch(event.request));
  }
});


self.addEventListener('push',event=>{
  let data={};try{data=event.data?.json()||{}}catch{}
  event.waitUntil(self.registration.showNotification(data.title||'System CRM',{body:data.body||'Нове замовлення',icon:'/crm/assets/icon-192.png',tag:data.tag||'crm-order',data:{url:'/crm/'}}));
});
self.addEventListener('notificationclick',event=>{
  event.notification.close();
  event.waitUntil(clients.matchAll({type:'window',includeUncontrolled:true}).then(async list=>{
    for(const c of list){if(new URL(c.url).origin===self.location.origin&&new URL(c.url).pathname.startsWith('/crm/')){await c.focus();return c.navigate('/crm/');}}
    return clients.openWindow('/crm/');
  }));
});
