/* SPDX-License-Identifier: GPL-2.0-only
 * Read-only parsing of the single U-Boot environment block.
 *
 * F7005 keeps a 128 KiB env at 0x280000; SG350H keeps 512 KiB at 0x180000.
 * Both use the standard little-endian CRC over bytes[4..] and no envver
 * marker. Nothing here writes the block; the recovery image must never be
 * able to overwrite the MAC. */
#include "internal.h"

static size_t text_len(const char *p) {size_t n=0;while(p[n])n++;return n;}
static int same(const char *a,const char *b) {while(*a&&*a==*b){a++;b++;}return *a==*b;}
static int all_byte(const uint8_t *p,size_t n,uint8_t v) {
    while(n--)if(*p++!=v)return 0;
    return 1;
}
/* Value of key in the block, or 0 when absent. */
static const char *value(const uint8_t *blk,uint32_t size,const char *key,size_t klen) {
    const char *p=(const char *)blk+4,*end=(const char *)blk+size;
    while(p<end&&*p&&(uint8_t)*p!=0xff) {
        const char *item=p;
        while(p<end&&*p)p++;
        if(p==end)return 0;
        if((size_t)(p-item)>klen&&item[klen]=='='&&bw_equal(item,key,klen))
            return item+klen+1;
        p++;
    }
    return 0;
}
int bw_env_check_at(const struct bw_port *p,uint32_t off,uint32_t size,void *work,
                    size_t work_bytes,struct bw_env_status *st,int require_envver,
                    char error[BW_ERROR_SIZE]) {
    uint8_t *buf=work;uint32_t stored;
    if(!p||!p->read||!st||!buf||size<5||work_bytes<size)
        return bw_fail(error,"env check needs a read buffer for the env size");
    if(p->read(p->context,off,buf,size))return bw_fail(error,"env block read failed");
    bw_zero(st,sizeof(*st));
    if(all_byte(buf,size,0xff)||all_byte(buf,size,0x00)) {
        st->needs_repair=1;return 0;
    }
    stored=bw_le32(buf);
    st->crc_stored=stored;st->crc_calc=bw_crc32(buf+4,size-4);
    st->crc_ok=stored==st->crc_calc;
    {const char *v=value(buf,size,"envver",6);
     st->version_ok=require_envver?(v&&same(v,"1")):1;}
    {const char *m=value(buf,size,"ethaddr",7);
     if(m&&text_len(m)>=17)bw_copy(st->ethaddr,m,17);}
    st->needs_repair=!st->crc_ok||!st->version_ok;
    return 0;
}
int bw_env_check(const struct bw_port *p,void *work,size_t work_bytes,
                 struct bw_env_status *st,char error[BW_ERROR_SIZE]) {
    return bw_env_check_at(p,BW_ENV_F7005_OFFSET,BW_ENV_F7005_SIZE,work,
                           work_bytes,st,0,error);
}
