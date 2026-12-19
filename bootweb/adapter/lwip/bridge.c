/* SPDX-License-Identifier: GPL-2.0-only
 * Minimal raw-API TCP stream adapter. lwIP is BSD licensed and supplied from a
 * separate source directory; no Airoha hardware code is linked. One instance.
 */
#include "net_bridge.h"
#include "internal.h"
#include "lwip/init.h"
#include "lwip/netif.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"
#include "lwip/etharp.h"
#include "netif/ethernet.h"

#define STREAMS 3
#define RX_RING 16384u
#define DHCP_LEASES 8u
#define DHCP_POOL_START 100u
#define DHCP_SERVER_IP 0xc0a80901u
#define DHCP_SUBNET_MASK 0xffffff00u
#define DHCP_LEASE_SEC 3600u
struct connection {struct tcp_pcb *pcb;unsigned state,eof,head,count;uint8_t data[RX_RING];};
struct dhcp_lease {uint8_t mac[6];uint8_t used;};
static struct {
    struct bw_ethernet eth;
    struct netif iface;
    struct tcp_pcb *listener;
    struct connection streams[STREAMS];
    struct dhcp_lease leases[DHCP_LEASES];
    unsigned initialized,servicing,fault,lease_next;
    uint16_t ip_id;
    _Alignas(64) uint8_t tx[1536];
} net;
uint32_t bw_lwip_random(void) {return net.eth.random32?net.eth.random32(net.eth.context):0;}
_Noreturn void bw_lwip_assert(void) {net.fault=1;for(;;){} /* fatal invariant; never continue flashing */}
u32_t sys_now(void) {return net.eth.milliseconds?(u32_t)net.eth.milliseconds(net.eth.context):0;}
static void pump(void *unused);
static err_t transmit_frame(struct netif *iface,struct pbuf *p) {
    (void)iface;
    if(net.fault||p->tot_len>sizeof(net.tx)||pbuf_copy_partial(p,net.tx,p->tot_len,0)!=p->tot_len)return ERR_IF;
    return net.eth.send_frame(net.eth.context,net.tx,p->tot_len)<0?ERR_IF:ERR_OK;
}
static err_t interface_init(struct netif *iface) {
    iface->name[0]='b';iface->name[1]='w';iface->hwaddr_len=6;
    bw_copy(iface->hwaddr,net.eth.mac,6);iface->mtu=1500;
    iface->flags=NETIF_FLAG_BROADCAST|NETIF_FLAG_ETHARP;
    iface->output=etharp_output;iface->linkoutput=transmit_frame;return ERR_OK;
}
static uint16_t net_be16(const uint8_t *p) {return (uint16_t)(((uint16_t)p[0]<<8)|p[1]);}
static void put_be16(uint8_t *p,uint16_t v) {p[0]=(uint8_t)(v>>8);p[1]=(uint8_t)v;}
static void put_be32(uint8_t *p,uint32_t v) {
    p[0]=(uint8_t)(v>>24);p[1]=(uint8_t)(v>>16);p[2]=(uint8_t)(v>>8);p[3]=(uint8_t)v;
}
static uint32_t sum_words(uint32_t sum,const uint8_t *p,size_t n) {
    size_t i;
    for(i=0;i+1<n;i+=2)sum+=net_be16(p+i);
    if(i<n)sum+=(uint32_t)p[i]<<8;
    return sum;
}
static uint16_t finish_csum(uint32_t sum) {
    while(sum>>16)sum=(sum&0xffffu)+(sum>>16);
    return (uint16_t)~sum;
}
static uint32_t dhcp_lease_ip(const uint8_t mac[6]) {
    unsigned i;
    for(i=0;i<DHCP_LEASES;i++)if(net.leases[i].used&&bw_equal(net.leases[i].mac,mac,6u)) {
        return 0xc0a80900u+DHCP_POOL_START+i;
    }
    for(i=0;i<DHCP_LEASES;i++)if(!net.leases[i].used)break;
    if(i==DHCP_LEASES) {i=net.lease_next;net.lease_next=(net.lease_next+1u)%DHCP_LEASES;}
    bw_copy(net.leases[i].mac,mac,6u);net.leases[i].used=1u;
    return 0xc0a80900u+DHCP_POOL_START+i;
}
static void dhcp_release_ip(const uint8_t mac[6]) {
    unsigned i;
    for(i=0;i<DHCP_LEASES;i++)if(net.leases[i].used&&bw_equal(net.leases[i].mac,mac,6u))net.leases[i].used=0u;
}
static size_t dhcp_opt_u32(uint8_t *buf,size_t pos,uint8_t code,uint32_t v) {
    buf[pos++]=code;buf[pos++]=4u;put_be32(buf+pos,v);return pos+4u;
}
/* Minimal DHCPv4 server handled directly on L2 frames so lwIP stays UDP-free
 * (preserving the locked lwIP source list) and replies never stall on ARP for a
 * client that has not yet configured yiaddr. */
static int dhcp_try_handle(const uint8_t *f,size_t n) {
    static const uint8_t bcast[6]={0xffu,0xffu,0xffu,0xffu,0xffu,0xffu};
    static const uint8_t zero_mac[6]={0};
    static const uint8_t cookie[4]={0x63u,0x82u,0x53u,0x63u};
    const uint8_t *ip,*udp,*dhcp;
    size_t ihl,ip_len,udp_len,dhcp_len,pos,opt_pos;
    uint32_t dst_ip,req_ip=0,srv_id=0,ciaddr,yiaddr=0,dst_ip_out;
    uint16_t flags,udp_out_len,ip_out_len,ucsum;
    uint8_t msg_type=0,reply_type=0,dst_mac[6];
    uint8_t *ip_out,*udp_out,*rep;
    if(!net.initialized||net.fault||n<14u+20u+8u+240u||n>1536u)return 0;
    if(net_be16(f+12)!=0x0800u)return 0;
    if(!bw_equal(f,bcast,6u)&&!bw_equal(f,net.eth.mac,6u))return 0;
    ip=f+14;
    if((ip[0]>>4)!=4u)return 0;
    ihl=(size_t)(ip[0]&0x0fu)*4u;
    if(ihl<20u||14u+ihl+8u+240u>n)return 0;
    ip_len=net_be16(ip+2);
    if(ip_len<ihl+8u+240u||14u+ip_len>n)return 0;
    if((ip[6]&0x3fu)!=0u||ip[7]!=0u||ip[9]!=17u)return 0;
    dst_ip=bw_be32(ip+16);
    if(dst_ip!=0xffffffffu&&dst_ip!=DHCP_SERVER_IP)return 0;
    if(finish_csum(sum_words(0,ip,ihl))!=0u)return 0;
    udp=ip+ihl;
    if(net_be16(udp)!=68u||net_be16(udp+2)!=67u)return 0;
    udp_len=net_be16(udp+4);
    if(udp_len<8u+240u||ihl+udp_len>ip_len)return 0;
    if(net_be16(udp+6)!=0u) {
        uint32_t s=sum_words(0,ip+12,8u)+17u+udp_len;
        if(finish_csum(sum_words(s,udp,udp_len))!=0u)return 0;
    }
    dhcp=udp+8;dhcp_len=udp_len-8u;
    if(dhcp[0]!=1u||dhcp[1]!=1u||dhcp[2]!=6u||!bw_equal(dhcp+236,cookie,4u))return 0;
    if(bw_equal(dhcp+28,zero_mac,6u)||(dhcp[28]&1u))return 1;
    pos=240u;
    while(pos<dhcp_len) {
        uint8_t opt=dhcp[pos++],olen;
        if(opt==0u)continue;
        if(opt==255u)break;
        if(pos>=dhcp_len)break;
        olen=dhcp[pos++];
        if(olen>dhcp_len-pos)break;
        if(opt==53u&&olen>=1u)msg_type=dhcp[pos];
        else if(opt==50u&&olen==4u)req_ip=bw_be32(dhcp+pos);
        else if(opt==54u&&olen==4u)srv_id=bw_be32(dhcp+pos);
        pos+=olen;
    }
    ciaddr=bw_be32(dhcp+12);
    flags=net_be16(dhcp+10);
    if(msg_type==1u) {
        yiaddr=dhcp_lease_ip(dhcp+28);reply_type=2u;
    } else if(msg_type==3u) {
        uint32_t assigned,wanted;
        if(srv_id!=0u&&srv_id!=DHCP_SERVER_IP)return 1;
        assigned=dhcp_lease_ip(dhcp+28);
        wanted=req_ip?req_ip:ciaddr;
        /* Send DHCPNAK when a client requests a stale foreign-subnet lease so
         * Windows/macOS immediately fall back to DHCPDISCOVER. */
        if(wanted==assigned) {yiaddr=assigned;reply_type=5u;}
        else {yiaddr=0u;reply_type=6u;}
    } else if(msg_type==8u) {
        if(ciaddr==0u)return 1;
        yiaddr=0u;reply_type=5u;
    } else if(msg_type==7u) {
        if(srv_id==0u||srv_id==DHCP_SERVER_IP)dhcp_release_ip(dhcp+28);
        return 1;
    } else {
        return 1;
    }
    if(reply_type==6u||(flags&0x8000u)) {
        bw_copy(dst_mac,bcast,6u);dst_ip_out=0xffffffffu;
    } else if(ciaddr!=0u) {
        bw_copy(dst_mac,f+6,6u);dst_ip_out=ciaddr;
    } else {
        bw_copy(dst_mac,dhcp+28,6u);dst_ip_out=yiaddr;
    }
    bw_zero(net.tx,14u+20u+8u+300u);
    rep=net.tx+14u+20u+8u;
    rep[0]=2u;rep[1]=1u;rep[2]=6u;
    bw_copy(rep+4,dhcp+4,4u);
    bw_copy(rep+10,dhcp+10,2u);
    if(reply_type!=6u) {
        put_be32(rep+16,yiaddr);
        if(yiaddr)put_be32(rep+20,DHCP_SERVER_IP);
    }
    bw_copy(rep+24,dhcp+24,4u);
    bw_copy(rep+28,dhcp+28,16u);
    bw_copy(rep+236,cookie,4u);
    opt_pos=240u;
    rep[opt_pos++]=53u;rep[opt_pos++]=1u;rep[opt_pos++]=reply_type;
    opt_pos=dhcp_opt_u32(rep,opt_pos,54u,DHCP_SERVER_IP);
    if(reply_type==2u||(reply_type==5u&&yiaddr!=0u)) {
        opt_pos=dhcp_opt_u32(rep,opt_pos,51u,DHCP_LEASE_SEC);
        opt_pos=dhcp_opt_u32(rep,opt_pos,58u,DHCP_LEASE_SEC/2u);
        opt_pos=dhcp_opt_u32(rep,opt_pos,59u,(DHCP_LEASE_SEC*7u)/8u);
    }
    if(reply_type!=6u) {
        opt_pos=dhcp_opt_u32(rep,opt_pos,1u,DHCP_SUBNET_MASK);
        opt_pos=dhcp_opt_u32(rep,opt_pos,3u,DHCP_SERVER_IP);
        opt_pos=dhcp_opt_u32(rep,opt_pos,6u,DHCP_SERVER_IP);
    }
    rep[opt_pos++]=255u;
    if(opt_pos<300u)opt_pos=300u;
    udp_out=net.tx+14u+20u;
    udp_out_len=(uint16_t)(8u+opt_pos);
    put_be16(udp_out,67u);put_be16(udp_out+2,68u);put_be16(udp_out+4,udp_out_len);put_be16(udp_out+6,0u);
    ip_out=net.tx+14u;
    ip_out_len=(uint16_t)(20u+udp_out_len);
    ip_out[0]=0x45u;put_be16(ip_out+2,ip_out_len);put_be16(ip_out+4,++net.ip_id);
    ip_out[8]=64u;ip_out[9]=17u;
    put_be32(ip_out+12,DHCP_SERVER_IP);put_be32(ip_out+16,dst_ip_out);
    put_be16(ip_out+10,finish_csum(sum_words(0,ip_out,20u)));
    ucsum=finish_csum(sum_words(sum_words(0,ip_out+12,8u)+17u+udp_out_len,udp_out,udp_out_len));
    if(!ucsum)ucsum=0xffffu;
    put_be16(udp_out+6,ucsum);
    bw_copy(net.tx,dst_mac,6u);bw_copy(net.tx+6,net.eth.mac,6u);put_be16(net.tx+12,0x0800u);
    if(net.eth.send_frame(net.eth.context,net.tx,(size_t)(14u+ip_out_len))<0)net.fault=1;
    return 1;
}
static void receive_frame(void *unused,const void *frame,size_t n) {
    struct pbuf *p;(void)unused;
    if(net.fault||n<14||n>1536)return;
    if(dhcp_try_handle(frame,n))return;
    p=pbuf_alloc(PBUF_RAW,(u16_t)n,PBUF_POOL);if(!p)return;
    if(pbuf_take(p,frame,(u16_t)n)!=ERR_OK||net.iface.input(p,&net.iface)!=ERR_OK)pbuf_free(p);
}
static void pump(void *unused) {
    (void)unused;
    if(net.servicing||net.fault)return;net.servicing=1;
    if(net.eth.watchdog)net.eth.watchdog(net.eth.context);
    if(net.initialized) {
        if(net.eth.poll_frames(net.eth.context,receive_frame,0)<0)net.fault=1;
        sys_check_timeouts();
    }
    net.servicing=0;
}
static void error_callback(void *arg,err_t error) {
    struct connection *c=arg;(void)error;
    if(c){if(c->state==1)bw_zero(c,sizeof(*c));else{c->pcb=0;c->eof=1;c->state=3;}}
}
static err_t receive_callback(void *arg,struct tcp_pcb *pcb,struct pbuf *p,err_t error) {
    struct connection *c=arg;size_t i;(void)pcb;
    if(!c)return ERR_ARG;
    if(!p){c->eof=1;return ERR_OK;}
    if(error!=ERR_OK)return error;
    if(p->tot_len>RX_RING-c->count)return ERR_MEM; /* lwIP retains and retries p */
    for(i=0;i<p->tot_len;) {
        unsigned at=(c->head+c->count+(unsigned)i)%RX_RING;u16_t z=(u16_t)(RX_RING-at);
        if(z>p->tot_len-i)z=(u16_t)(p->tot_len-i);
        if(pbuf_copy_partial(p,c->data+at,z,(u16_t)i)!=z)return ERR_BUF;
        i+=z;
    }
    c->count+=p->tot_len;
    pbuf_free(p);return ERR_OK;
}
static err_t accept_callback(void *arg,struct tcp_pcb *pcb,err_t error) {
    unsigned i;(void)arg;if(error!=ERR_OK)return error;
    for(i=0;i<STREAMS;i++)if(!net.streams[i].state)break;
    if(i==STREAMS){tcp_abort(pcb);return ERR_ABRT;}
    bw_zero(&net.streams[i],sizeof(net.streams[i]));net.streams[i].pcb=pcb;net.streams[i].state=1;
    tcp_arg(pcb,&net.streams[i]);tcp_recv(pcb,receive_callback);tcp_err(pcb,error_callback);
    tcp_nagle_disable(pcb);return ERR_OK;
}
static int open_listener(void *unused,uint32_t address,uint16_t port) {
    ip4_addr_t ip,mask,gw;err_t error;struct tcp_pcb *pcb;(void)unused;
    if(net.initialized||address!=0xc0a80901u||port!=80||net.fault)return -1;
    if(net.eth.start(net.eth.context)<0)return -1;
    lwip_init();IP4_ADDR(&ip,192,168,9,1);IP4_ADDR(&mask,255,255,255,0);IP4_ADDR(&gw,0,0,0,0);
    if(!netif_add(&net.iface,&ip,&mask,&gw,0,interface_init,ethernet_input))return -1;
    netif_set_default(&net.iface);netif_set_up(&net.iface);netif_set_link_up(&net.iface);
    pcb=tcp_new_ip_type(IPADDR_TYPE_V4);if(!pcb)return -1;
    if(tcp_bind(pcb,IP4_ADDR_ANY,port)!=ERR_OK){tcp_abort(pcb);return -1;}
    net.listener=tcp_listen_with_backlog_and_err(pcb,STREAMS,&error);
    if(!net.listener){tcp_abort(pcb);return -1;}
    tcp_accept(net.listener,accept_callback);net.initialized=1;return 0;
}
static int accept_stream(void *unused) {
    unsigned i;pump(unused);if(net.fault)return -1;
    for(i=0;i<STREAMS;i++)if(net.streams[i].state==1) {net.streams[i].state=2;return (int)i+1;}return 0;
}
static struct connection *stream(int fd) {return fd>0&&fd<=STREAMS&&net.streams[fd-1].state?&net.streams[fd-1]:0;}
static int read_stream(void *unused,int fd,void *dst,size_t n,uint32_t timeout) {
    struct connection *c=stream(fd);uint64_t start=sys_now();uint8_t *out=dst;size_t done=0;
    if(!c||n>0x7fffffff)return -1;
    while(!c->count) {
        if(c->eof||net.fault||!c->pcb)return 0;
        pump(unused);if((u32_t)(sys_now()-(u32_t)start)>=timeout)return -1;
    }
    if(n>c->count)n=c->count;
    while(done<n) {out[done++]=c->data[c->head];c->head=(c->head+1)%RX_RING;c->count--;}
    if(c->pcb)tcp_recved(c->pcb,(u16_t)done);return (int)done;
}
static int write_stream(void *unused,int fd,const void *src,size_t n) {
    struct connection *c=stream(fd);u32_t start=sys_now();err_t error;u16_t take;
    if(!c||!c->pcb||net.fault)return -1;
    if(!n)return 0;
    for(;;) {
        if(!c->pcb||net.fault)return -1;
        take=tcp_sndbuf(c->pcb);if(take>n)take=(u16_t)n;
        error=take?tcp_write(c->pcb,src,take,TCP_WRITE_FLAG_COPY):ERR_MEM;
        if(error==ERR_OK){tcp_output(c->pcb);return take;}
        if(error!=ERR_MEM||(u32_t)(sys_now()-start)>=5000)return -1;
        pump(unused);
    }
}
static void close_stream(void *unused,int fd) {
    struct connection *c=stream(fd);struct tcp_pcb *pcb;(void)unused;if(!c)return;
    pcb=c->pcb;
    if(pcb) {
        tcp_arg(pcb,0);tcp_recv(pcb,0);tcp_err(pcb,0);tcp_sent(pcb,0);tcp_poll(pcb,0,0);
        if(tcp_close(pcb)!=ERR_OK)tcp_abort(pcb);
    }
    bw_zero(c,sizeof(*c));
}
static uint64_t milliseconds(void *unused) {(void)unused;return net.eth.milliseconds(net.eth.context);}
int bw_lwip_bind(struct bw_platform *p,const struct bw_ethernet *eth) {
    if(!p||!eth||!eth->start||!eth->send_frame||!eth->poll_frames||!eth->milliseconds||!eth->random32||net.initialized)return -1;
    /* This binds transport only, NEVER elevates a NAND or flash capability. */
    bw_zero(&net,sizeof(net));bw_copy(&net.eth,eth,sizeof(*eth));
    p->listen=open_listener;p->accept=accept_stream;p->recv=read_stream;p->send=write_stream;
    p->close=close_stream;p->poll=pump;p->milliseconds=milliseconds;return 0;
}
