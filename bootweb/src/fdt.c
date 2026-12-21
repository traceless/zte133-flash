/* SPDX-License-Identifier: GPL-2.0-only */
#include "internal.h"
struct tree {const uint8_t *p,*str;size_t total,begin,end,strings;};
typedef int (*visit)(void *,const char *,const char *,const uint8_t *,size_t);
static size_t slen(const char *p) {size_t n=0;while(p[n])n++;return n;}
static int zeros(const uint8_t *p,size_t n) {while(n--)if(*p++)return 0;return 1;}
static int in_range(size_t off,size_t n,size_t total) {return off<=total && n<=total-off;}
static int overlap(size_t a,size_t n,size_t b,size_t m) {return a<b+m && b<a+n;}
static int open_tree(struct tree *t,const uint8_t *p,size_t len) {
    uint32_t st,sz,ss,ns,rv,v,compat;size_t r;
    if(len<40||bw_be32(p)!=0xd00dfeed)return -1;
    t->total=bw_be32(p+4);st=bw_be32(p+8);ss=bw_be32(p+12);rv=bw_be32(p+16);
    v=bw_be32(p+20);compat=bw_be32(p+24);ns=bw_be32(p+32);sz=bw_be32(p+36);
    if(t->total<40||t->total>len||!zeros(p+t->total,len-t->total)||v!=17||compat>17||compat<16||
       st<40||ss<40||rv<40||(st&3)||(rv&7)||!in_range(st,sz,t->total)||
       !in_range(ss,ns,t->total)||overlap(st,sz,ss,ns))return -1;
    for(r=rv;in_range(r,16,t->total);r+=16) {
        if(overlap(r,16,st,sz)||overlap(r,16,ss,ns))return -1;
        if(zeros(p+r,16))break;
    }
    if(!in_range(r,16,t->total))return -1;
    t->p=p;t->str=p+ss;t->begin=st;t->end=st+sz;t->strings=ns;return 0;
}
/* Bounded structure walk. Reject multiple roots and properties after children.
 * Every queried security-relevant property rejects duplicates; partition path
 * and label uniqueness is checked by the fixed target/alias pass below. */
static int walk(struct tree *t,visit fn,void *ctx) {
    char path[512];size_t lens[32],pos=t->begin,plen=0;int depth=-1,ended=0;
    unsigned nodes=0,roots=0,children_started[32];
    path[0]=0;
    while(pos+4<=t->end) {
        uint32_t tag=bw_be32(t->p+pos);pos+=4;
        if(tag==1) {
            size_t start=pos,n;
            if(depth>=0)children_started[depth]=1;
            while(pos<t->end&&t->p[pos]) {if(t->p[pos]<0x20||t->p[pos]=='/')return -1;pos++;}
            if(pos==t->end||++depth>=32||++nodes>2048)return -1;
            if(!depth&&roots++)return -1;
            children_started[depth]=0;
            n=pos-start;pos=(pos+4)&~(size_t)3;
            if(pos>t->end || (!depth&&n) || (depth&&!n) || plen+n+2>sizeof(path))return -1;
            lens[depth]=plen;
            if(depth) {path[plen++]='/';bw_copy(path+plen,t->p+start,n);plen+=n;path[plen]=0;}
            if(fn(ctx,path,0,0,0))return -1;
        } else if(tag==2) {
            if(depth<0)return -1;plen=lens[depth--];path[plen]=0;
        } else if(tag==3) {
            uint32_t size,off;size_t name_end;
            if(depth<0||children_started[depth]||pos+8>t->end)return -1;
            size=bw_be32(t->p+pos);off=bw_be32(t->p+pos+4);pos+=8;
            if(off>=t->strings||!in_range(pos,size,t->end))return -1;
            for(name_end=off;name_end<t->strings&&t->str[name_end];name_end++){}
            if(name_end==t->strings||name_end==off)return -1;
            if(fn(ctx,path,(const char *)t->str+off,t->p+pos,size))return -1;
            pos=(pos+size+3)&~(size_t)3;if(pos>t->end)return -1;
        } else if(tag==4) { /* FDT_NOP */
        } else if(tag==9) {if(depth!=-1||nodes==0)return -1;ended=1;break;}
        else return -1;
        if(!(pos&0xfffu))bw_poll();
    }
    return ended&&zeros(t->p+pos,t->end-pos)?0:-1;
}
struct query {const char *path,*name;const uint8_t *value;size_t size;unsigned found,nodes;};
static int query_cb(void *v,const char *path,const char *name,const uint8_t *data,size_t n) {
    struct query *q=v;
    if(!name&&bw_string(path,q->path)) {if(q->nodes++)return -1;return 0;}
    if(name&&bw_string(path,q->path)&&bw_string(name,q->name)) {if(q->found++)return -1;q->value=data;q->size=n;}
    return 0;
}
static int get(struct tree *t,const char *path,const char *name,struct query *q) {
    q->path=path;q->name=name;q->value=0;q->size=0;q->found=0;q->nodes=0;
    return walk(t,query_cb,q);
}
static int string_list_count(const uint8_t *p,size_t n,const char *want) {
    size_t at=0,w=slen(want);int found=0;
    if(!n)return -1;
    while(at<n) {
        size_t end=at;while(end<n&&p[end])end++;
        if(end==n||end==at)return -1;
        if(end-at==w&&bw_equal(p+at,want,w))found++;
        at=end+1;
    }
    return found;
}
static int string_list(const uint8_t *p,size_t n,const char *want) {return string_list_count(p,n,want)==1;}
struct discovery {char parent[384],children[16][512];unsigned parents,count;};
static int discover(void *v,const char *path,const char *name,const uint8_t *p,size_t n) {
    struct discovery *d=v;
    if(name&&bw_string(name,"compatible")) {
        int count=string_list_count(p,n,"fixed-partitions");
        if(count<0||count>1)return -1;
        if(count) {
            size_t len=slen(path);if(++d->parents!=1||len>=sizeof(d->parent))return -1;
            bw_copy(d->parent,path,len+1);
        }
    }
    return 0;
}
static int children(void *v,const char *path,const char *name,const uint8_t *p,size_t n) {
    struct discovery *d=v;size_t len=slen(d->parent),i;(void)p;(void)n;
    if(name||slen(path)<=len+1||!bw_equal(path,d->parent,len)||path[len]!='/')return 0;
    for(i=len+1;path[i];i++)if(path[i]=='/')return 0;
    if(d->count==16)return -1;
    bw_copy(d->children[d->count++],path,slen(path)+1);return 0;
}
static int enabled(struct tree *t,const char *path,struct query *q) {
    if(get(t,path,"status",q))return 0;
    return !q->found||(q->size==5&&bw_equal(q->value,"okay",5))||(q->size==3&&bw_equal(q->value,"ok",3));
}
/* BW_LAYOUT_F7005: there are no mtdN aliases (DT order is the /dev/mtdN
 * numbering) and /chosen carries no bootargs because
 * CONFIG_CMDLINE_FROM_BOOTLOADER makes the U-Boot environment authoritative.
 * The optional leading "whole flash" view is ignored: it is not a real
 * partition and bootweb never writes it. */
static int no_mtd_alias(void *v,const char *path,const char *name,const uint8_t *p,size_t n) {
    unsigned *count=v;(void)p;(void)n;
    if(!name||!bw_string(path,"/aliases")||slen(name)<3||!bw_equal(name,"mtd",3))return 0;
    ++*count;return -1;
}
static int f7005(struct tree *t,char *error) {
    static const char *names[5]={"u-boot","others","parameter tags","kernel","ubi"};
    static const uint32_t offs[5]={0,0x300000,0x500000,0x700000,0x1700000};
    static const uint32_t sizes[5]={0x300000,0x200000,0x200000,0x1000000,0xe900000};
    static const unsigned readonly[5]={1,1,1,0,0};
    const char *parts[5];
    struct discovery d;struct query q;char ancestor[384];size_t len;unsigned i,mtd=0,real=0;
    bw_zero(&d,sizeof(d));
    if(walk(t,discover,&d)||d.parents!=1||walk(t,children,&d))
        return bw_fail(error,"invalid/ambiguous FDT partition tree");
    if(get(t,"","compatible",&q)||!q.found||!string_list(q.value,q.size,BW_FDT_F7005))
        return bw_fail(error,"wrong FDT board");
    if(get(t,"/chosen","bootargs",&q)||q.found)
        return bw_fail(error,"FDT must not carry bootargs (U-Boot env owns them)");
    if(get(t,d.parent,"#address-cells",&q)||!q.found||q.size!=4||bw_be32(q.value)!=1||
       get(t,d.parent,"#size-cells",&q)||!q.found||q.size!=4||bw_be32(q.value)!=1)
        return bw_fail(error,"unsupported FDT partition cells");
    if(d.count<5||d.count>6)return bw_fail(error,"FDT must describe 5 partitions");
    if(!enabled(t,d.parent,&q)||walk(t,no_mtd_alias,&mtd))
        return bw_fail(error,"disabled FDT table / unexpected mtd alias");
    bw_copy(ancestor,d.parent,slen(d.parent)+1);
    for(;;) {
        if(!enabled(t,ancestor,&q))return bw_fail(error,"disabled FDT flash ancestor");
        len=slen(ancestor);if(!len)break;
        while(len&&ancestor[len-1]!='/')len--;
        ancestor[len?len-1:0]=0;
    }
    for(i=0;i<d.count;i++) {
        if(get(t,d.children[i],"label",&q)||!q.found)
            return bw_fail(error,"FDT partition label missing");
        if(q.size==12&&bw_equal(q.value,"whole flash",12))continue;
        if(real==5)return bw_fail(error,"FDT describes more than 5 partitions");
        parts[real++]=d.children[i];
    }
    if(real!=5)return bw_fail(error,"FDT must describe 5 partitions");
    for(i=0;i<5;i++) {
        if(get(t,parts[i],"label",&q)||!q.found||q.size!=slen(names[i])+1||
           !bw_equal(q.value,names[i],q.size))
            return bw_fail(error,"FDT partition order/label changed");
        if(get(t,parts[i],"reg",&q)||!q.found||q.size!=8||
           bw_be32(q.value)!=offs[i]||bw_be32(q.value+4)!=sizes[i])
            return bw_fail(error,"FDT layout mismatch (u-boot/others/tags/kernel/ubi)");
        if(!enabled(t,parts[i],&q))return bw_fail(error,"disabled FDT partition");
        if(readonly[i]&&(get(t,parts[i],"read-only",&q)||!q.found||q.size))
            return bw_fail(error,"FDT omits protected read-only partition");
    }
    return 0;
}
/* --- FIT (Flattened Image Tree) gate -------------------------------------
 * Package members may carry the vendor's native .itb container. This only
 * proves that the buffer is a structurally valid FIT with at least one image
 * holding inline data and a configuration selecting such an image. Hashes and
 * signatures are NOT verified: the stock U-Boot boots an unsigned FIT, so
 * claiming authenticity here would be false. */
#define FIT_MAX 16
#define FIT_NAME 63
struct fit {
    char image[FIT_MAX][FIT_NAME+1];
    unsigned data[FIT_MAX];
    const uint8_t *raw[FIT_MAX];
    size_t raw_len[FIT_MAX];
    unsigned char flat_dt[FIT_MAX];
    unsigned images,configs,refs,seen_images,seen_configs;
    char ref[FIT_MAX][FIT_NAME+1];
};
/* 1 = direct child, 0 = other path, -1 = name too long/embedded slash. */
static int direct_child(const char *path,const char *prefix,char *leaf,size_t cap) {
    size_t n=slen(prefix),i;
    if(slen(path)<=n||!bw_equal(path,prefix,n))return 0;
    for(i=n;path[i];i++)if(path[i]=='/')return 0;
    if(i-n>cap)return -1;
    bw_copy(leaf,path+n,i-n+1);
    return 1;
}
static int image_slot(struct fit *f,const char *name) {
    unsigned i;
    for(i=0;i<f->images;i++)if(bw_string(f->image[i],name))return (int)i;
    if(f->images==FIT_MAX)return -1;
    bw_copy(f->image[f->images],name,slen(name)+1);
    return (int)f->images++;
}
static int fit_visit(void *v,const char *path,const char *name,const uint8_t *p,size_t n) {
    struct fit *f=v;char leaf[FIT_NAME+1];int k;
    if(!name) {
        if(bw_string(path,"/images")) {if(f->seen_images++)return -1;return 0;}
        if(bw_string(path,"/configurations")) {if(f->seen_configs++)return -1;return 0;}
        k=direct_child(path,"/images/",leaf,sizeof(leaf));
        if(k<0||(k&&image_slot(f,leaf)<0))return -1;
        if(k)return 0;
        k=direct_child(path,"/configurations/",leaf,sizeof(leaf));
        if(k<0)return -1;
        if(k&&f->configs++>=FIT_MAX)return -1;
        return 0;
    }
    k=direct_child(path,"/images/",leaf,sizeof(leaf));
    if(k<0)return -1;
    if(k&&bw_string(name,"data")) {
        int i=image_slot(f,leaf);
        if(i<0||!n)return -1;
        f->data[i]=1;f->raw[i]=p;f->raw_len[i]=n;
    }
    if(k&&bw_string(name,"type")&&n>=7&&bw_equal(p,"flat_dt",7)) {
        int i=image_slot(f,leaf);
        if(i<0)return -1;
        f->flat_dt[i]=1;
    }
    k=direct_child(path,"/configurations/",leaf,sizeof(leaf));
    if(k<0)return -1;
    if(k&&bw_string(name,"kernel")) {
        if(f->refs==FIT_MAX||!n||n>FIT_NAME||p[n-1]||slen((const char *)p)!=n-1)return -1;
        bw_copy(f->ref[f->refs++],p,n);
    }
    return 0;
}
int bw_fit_check(const uint8_t *data,size_t length,char *error) {
    struct tree t;struct fit f;unsigned i,j;int found;
    if(open_tree(&t,data,length))return bw_fail(error,"invalid FIT header");
    bw_zero(&f,sizeof(f));
    if(walk(&t,fit_visit,&f))return bw_fail(error,"invalid FIT structure");
    if(!f.seen_images||!f.seen_configs||!f.images||!f.configs)
        return bw_fail(error,"FIT carries no images/configurations");
    if(!f.refs)return bw_fail(error,"FIT configuration selects no kernel");
    for(i=0;i<f.refs;i++) {
        found=0;
        for(j=0;j<f.images;j++)
            if(bw_string(f.image[j],f.ref[i])&&f.data[j]) {found=1;break;}
        if(!found)return bw_fail(error,"FIT kernel image is missing/empty");
    }
    return 0;
}
int bw_fit_dtb(const uint8_t *data,size_t length,const uint8_t **out,size_t *out_len,char *error) {
    struct tree t;struct fit f;unsigned i,hit=0;
    if(out)*out=0;if(out_len)*out_len=0;
    if(open_tree(&t,data,length))return bw_fail(error,"invalid FIT header");
    bw_zero(&f,sizeof(f));
    if(walk(&t,fit_visit,&f))return bw_fail(error,"invalid FIT structure");
    for(i=0;i<f.images;i++) {
        if(f.flat_dt[i]&&f.raw_len[i]) {
            if(hit++)return bw_fail(error,"FIT carries multiple flat_dt images");
            if(out)*out=f.raw[i];
            if(out_len)*out_len=f.raw_len[i];
        }
    }
    if(!hit)return bw_fail(error,"FIT carries no flat_dt image");
    return 0;
}
/* BW_LAYOUT_D840L: six fixed partitions in D840L DTS declaration order (DT
 * order is the /dev/mtdN numbering), no /chosen bootargs and no mtd aliases.
 * u-boot, parameter tags and wlan must be read-only; kernel and ubi are the
 * write targets and must not be read-only; others is accepted either way so
 * the stock read-only DTB and the bootweb-enabled writable DTB both validate. */
static int d840l(struct tree *t,char *error) {
    static const char *names[6]={"u-boot","parameter tags","kernel","others","wlan","ubi"};
    static const uint32_t offs[6]={0,0x1d00000,0x200000,0x1800000,0x1900000,0x2000000};
    static const uint32_t sizes[6]={0x200000,0x300000,0x1600000,0x100000,0x400000,0xe000000};
    static const unsigned readonly[6]={1,1,0,0,1,0};
    static const unsigned writable[6]={0,0,1,0,0,1};
    const char *parts[6];
    struct discovery d;struct query q;char ancestor[384];size_t len;unsigned i,mtd=0,real=0;
    bw_zero(&d,sizeof(d));
    if(walk(t,discover,&d)||d.parents!=1||walk(t,children,&d))
        return bw_fail(error,"invalid/ambiguous FDT partition tree");
    if(get(t,"","compatible",&q)||!q.found||!string_list(q.value,q.size,BW_FDT_D840L))
        return bw_fail(error,"wrong FDT board");
    if(get(t,"/chosen","bootargs",&q)||q.found)
        return bw_fail(error,"FDT must not carry bootargs (U-Boot env owns them)");
    if(get(t,d.parent,"#address-cells",&q)||!q.found||q.size!=4||bw_be32(q.value)!=1||
       get(t,d.parent,"#size-cells",&q)||!q.found||q.size!=4||bw_be32(q.value)!=1)
        return bw_fail(error,"unsupported FDT partition cells");
    if(d.count<6||d.count>7)return bw_fail(error,"FDT must describe 6 partitions");
    if(!enabled(t,d.parent,&q)||walk(t,no_mtd_alias,&mtd))
        return bw_fail(error,"disabled FDT table / unexpected mtd alias");
    bw_copy(ancestor,d.parent,slen(d.parent)+1);
    for(;;) {
        if(!enabled(t,ancestor,&q))return bw_fail(error,"disabled FDT flash ancestor");
        len=slen(ancestor);if(!len)break;
        while(len&&ancestor[len-1]!='/')len--;
        ancestor[len?len-1:0]=0;
    }
    for(i=0;i<d.count;i++) {
        if(get(t,d.children[i],"label",&q)||!q.found)
            return bw_fail(error,"FDT partition label missing");
        if(q.size==12&&bw_equal(q.value,"whole flash",12))continue;
        if(real==6)return bw_fail(error,"FDT describes more than 6 partitions");
        parts[real++]=d.children[i];
    }
    if(real!=6)return bw_fail(error,"FDT must describe 6 partitions");
    for(i=0;i<6;i++) {
        if(get(t,parts[i],"label",&q)||!q.found||q.size!=slen(names[i])+1||
           !bw_equal(q.value,names[i],q.size))
            return bw_fail(error,"FDT partition order/label changed");
        if(get(t,parts[i],"reg",&q)||!q.found||q.size!=8||
           bw_be32(q.value)!=offs[i]||bw_be32(q.value+4)!=sizes[i])
            return bw_fail(error,"FDT layout mismatch (u-boot/tags/kernel/others/wlan/ubi)");
        if(!enabled(t,parts[i],&q))return bw_fail(error,"disabled FDT partition");
        if(readonly[i]&&(get(t,parts[i],"read-only",&q)||!q.found||q.size))
            return bw_fail(error,"FDT omits protected read-only partition");
        if(writable[i]&&get(t,parts[i],"read-only",&q)==0&&q.found)
            return bw_fail(error,"FDT marks kernel/ubi read-only");
    }
    return 0;
}
/* SG350H stage 1 only writes kernel1; the FIT flat_dt compatible is the board
 * gate. The full 7-partition/mtd-concat validator belongs to direct-UBI mode. */
static int sg350h(struct tree *t,char *error) {
    struct query q;
    if(get(t,"","compatible",&q)||!q.found||!string_list(q.value,q.size,BW_FDT_SG350H))
        return bw_fail(error,"wrong FDT board");
    return 0;
}
int bw_fdt_layout(const uint8_t *data,size_t length,uint32_t layout,char *error) {
    /* The FDT only validates the DTB that is about to be written; it never
     * selects the layout. New models add their validator here. */
    struct tree t;
    if(layout>=BW_LAYOUT_COUNT)
        return bw_fail(error,"unsupported partition layout id");
    if(open_tree(&t,data,length))
        return bw_fail(error,"invalid/ambiguous FDT partition tree");
    if(layout==BW_LAYOUT_SG350H)return sg350h(&t,error);
    if(layout==BW_LAYOUT_D840L)return d840l(&t,error);
    return f7005(&t,error);
}
int bw_fdt_detect(const uint8_t *data,size_t length,uint32_t *layout) {
    char error[BW_ERROR_SIZE];
    static const uint32_t order[]={BW_LAYOUT_F7005,BW_LAYOUT_SG350H,BW_LAYOUT_D840L};
    unsigned i;
    if(!layout)return -1;
    for(i=0;i<sizeof(order)/sizeof(order[0]);i++)
        if(!bw_fdt_layout(data,length,order[i],error)) {*layout=order[i];return 0;}
    return -1;
}
