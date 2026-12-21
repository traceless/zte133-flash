/* SPDX-License-Identifier: GPL-2.0-only */
#include "internal.h"
/* Package directory is "sysupgrade-<board id>"; the board id comes from the
 * layout table so a new model only changes its table entry. */
static void dirname(char out[64],const char *board) {
    const char *s="sysupgrade-";size_t i=0;
    while(*s&&i<63)out[i++]=*s++;
    while(*board&&i<63)out[i++]=*board++;
    out[i]=0;
}
struct member {size_t off,len;};
static int all_zero(const uint8_t *p,size_t n) {while(n--)if(*p++)return 0;return 1;}
static size_t length(const char *p) {size_t n=0;while(p[n])n++;return n;}
static int text(const uint8_t *p,size_t n,const char *s) {return n==length(s)&&bw_equal(p,s,n);}
static int octal(const uint8_t *p,size_t n,size_t *out) {
    size_t i=0,v=0;int digits=0,ended=0;
    for(;i<n;i++) {
        if(p[i]==' '||p[i]==0) {if(digits)ended=1;continue;}
        if(ended||p[i]<'0'||p[i]>'7'||v>(SIZE_MAX-7)/8)return -1;
        v=v*8+(p[i]-'0');digits=1;
    }
    if(!digits)return -1;*out=v;return 0;
}
/* "dir/leaf" without building a string: dir is the layout's package directory
 * (sysupgrade-<board>), leaf one of CONTROL/kernel/dtb/<root_name>. */
static int joined(const uint8_t *p,size_t n,const char *dir,const char *leaf) {
    size_t d=length(dir),l=length(leaf);
    return n==d+1+l&&bw_equal(p,dir,d)&&p[d]=='/'&&bw_equal(p+d+1,leaf,l);
}
static int is_dir(const uint8_t *p,size_t n,const char *dir) {
    size_t d=length(dir);
    return (n==d&&bw_equal(p,dir,d))||(n==d+1&&bw_equal(p,dir,d)&&p[d]=='/');
}
static int tar(const uint8_t *p,size_t n,int system,const char *dir,const char *rootname,
               struct member m[4],char *error) {
    static const char *boot[3]={"CONTROL","uboot.bin","sha256sums"};
    size_t pos=0;unsigned seen=0,seen_dir=0;const unsigned count=system?4:3;
    while(pos<=n && n-pos>=512) {
        const uint8_t *h=p+pos;size_t sum=0,saved,size,i,namelen;unsigned j;
        if(all_zero(h,512)) {
            if(n-pos<1024||!all_zero(h,n-pos))return bw_fail(error,"truncated/concatenated tar end");
            /* D5 kernel+dtb-only packages may omit root; CONTROL/kernel/dtb
             * are always mandatory. */
            if(system ? ((seen&11u)!=11u) : (seen!=((1u<<count)-1)))
                return bw_fail(error,"missing archive member");
            return 0;
        }
        for(i=0;i<512;i++)sum+=i>=148&&i<156?' ':h[i];
        if(octal(h+148,8,&saved)||saved!=sum)return bw_fail(error,"tar header checksum mismatch");
        if(!bw_equal(h+257,"ustar",5)||!(h[262]==0||h[262]==' ')||!all_zero(h+345,155)||!all_zero(h+157,100))
            return bw_fail(error,"unsupported tar format/prefix/link (no PAX/GNU extensions)");
        for(namelen=0;namelen<100&&h[namelen];namelen++){}
        if(namelen==100||!all_zero(h+namelen,100-namelen)||octal(h+124,12,&size))
            return bw_fail(error,"invalid tar name/size");
        pos+=512;if(size>n-pos)return bw_fail(error,"truncated archive payload");
        if(system && is_dir(h,namelen,dir)) {
            if(seen_dir++||h[156]!='5'||size)return bw_fail(error,"duplicate/invalid archive directory");
        } else {
            if(system) {
                /* Upstream sysupgrade-tar.sh names the root member "root";
                 * bench/release packages use rootfs.ubi. Accept both so the
                 * stock sysupgrade.bin can be uploaded without repacking. */
                if(joined(h,namelen,dir,"CONTROL"))j=0;
                else if(joined(h,namelen,dir,"kernel"))j=1;
                else if(joined(h,namelen,dir,"dtb"))j=2;
                else if(joined(h,namelen,dir,rootname)||
                        joined(h,namelen,dir,"root"))j=3;
                else j=count;
            } else for(j=0;j<count;j++)if(text(h,namelen,boot[j]))break;
            if(j==count)return bw_fail(error,"unexpected archive member/path");
            if(h[156]!='0'&&h[156]!=0)return bw_fail(error,"archive member is not a regular file");
            if(seen&(1u<<j))return bw_fail(error,"duplicate archive member");
            if(!size)return bw_fail(error,"empty archive member");
            if(j==0&&size>4096)return bw_fail(error,"CONTROL exceeds 4096 bytes");
            if(!system&&j==2&&size>512)return bw_fail(error,"sha256sums exceeds limit");
            seen|=1u<<j;m[j].off=pos;m[j].len=size;
        }
        if(size>SIZE_MAX-511)return bw_fail(error,"archive size overflow");
        i=(size+511)&~(size_t)511;
        if(i>n-pos||!all_zero(p+pos+size,i-size))return bw_fail(error,"truncated/nonzero tar padding");
        pos+=i;
    }
    return bw_fail(error,"tar has no complete end marker");
}
static int fwtool(const uint8_t *p,size_t n,uint32_t layout,size_t *end,char *error) {
    unsigned chunks=0;
    while(n>=16 && ++chunks<=4) {
        const uint8_t *h=p+n-16;uint32_t size=bw_be32(h+12);size_t start;
        if(bw_be32(h)!=0x46577830||size<16||size>n||!all_zero(h+9,3))return bw_fail(error,"missing/invalid fwtool trailer");
        if((bw_crc32(p,n-16)^0xffffffffu)!=bw_be32(h+4))return bw_fail(error,"fwtool CRC mismatch");
        start=n-size;
        if(h[8]==1) {
            if(size<24||!all_zero(p+start,8)||bw_json_metadata(p+start+8,size-24,layout,error))return bw_fail(error,error[0]?error:"invalid fwtool metadata header");
            *end=start;return 0;
        }
        if(h[8]!=0||size>65536)return bw_fail(error,"unsupported fwtool signature chunk");
        /* A signature chunk's CRC is checked, NOT its authenticity. */
        n=start;
    }
    return bw_fail(error,"missing fwtool metadata");
}
static int kernel(const uint8_t *p,size_t n,char *error) {
    uint8_t head[64];
    /* FIT (.itb) is a container, not a 64-byte-headed image: dispatch on the
     * FDT magic before the legacy checks. The production format stays legacy
     * uImage and is validated exactly as before. */
    if(n>=4&&bw_be32(p)==0xd00dfeed)return bw_fit_check(p,n,error);
    if(n<82||bw_be32(p)!=0x27051956||bw_be32(p+12)!=n-64)return bw_fail(error,"invalid/truncated uImage size");
    if(bw_be32(p+16)!=0x80200000||bw_be32(p+20)!=0x80200000||!bw_equal(p+28,(uint8_t[]){5,22,2,1},4))
        return bw_fail(error,"wrong uImage load/entry/type");
    bw_copy(head,p,64);bw_zero(head+4,4);
    if(bw_crc32(head,64)!=bw_be32(p+4))return bw_fail(error,"uImage header CRC mismatch");
    if(bw_crc32(p+64,n-64)!=bw_be32(p+24))return bw_fail(error,"uImage data CRC mismatch");
    if(!bw_equal(p+64,(uint8_t[]){0x1f,0x8b,8},3)||(p[67]&0xe0))return bw_fail(error,"invalid gzip kernel header");
    return 0;
}
static void span(struct bw_span *s,const uint8_t *p,struct member m,const char *name,uint32_t off,uint32_t cap) {
    bw_zero(s,sizeof(*s));s->data_offset=m.off;s->length=m.len;s->offset=off;s->capacity=cap;
    bw_copy(s->name,name,length(name)+1);bw_sha256(p+m.off,m.len,s->sha256);
}
/* The uImage name field (offset 32, 32 bytes) is the only board hint the image
 * carries; it is used to refuse a bootweb built for the other board, which
 * would otherwise leave the recovery page unusable. */
static int uimage_name_has(const uint8_t *p,const char *s) {
    size_t n=length(s),i,j;
    for(i=0;i+n<=32;i++) {
        for(j=0;j<n&&p[32+i+j]==(uint8_t)s[j];j++){}
        if(j==n)return 1;
    }
    return 0;
}
/* Bootweb self-update: one legacy uImage, exactly the shape U-Boot loads into
 * the slot. ih_load and ih_ep must be the payload address (0x93000000 on both
 * boards): the F7005 bootcmd reads the header there and U-Boot moves the data
 * down; the SG350H bootcmd reads the header 64 bytes earlier so the payload
 * already sits at the link address. A kernel uImage has a different load
 * address, so it cannot be mistaken for this target. */
static int bootweb_image(const uint8_t *p,size_t n,const struct bw_layout_info *li,
                         struct bw_result *out,char error[BW_ERROR_SIZE]) {
    struct member m;struct bw_result r;uint8_t head[64];
    if(!li->bootweb_capacity)return bw_fail(error,"this layout has no bootweb self-update slot");
    if(n<4096||n>li->bootweb_capacity)return bw_fail(error,"bootweb image length outside the fixed slot");
    if(bw_be32(p)!=0x27051956u||bw_be32(p+12)!=n-64)return bw_fail(error,"invalid/truncated bootweb uImage");
    if(bw_be32(p+16)!=li->payload_addr||bw_be32(p+20)!=li->payload_addr)
        return bw_fail(error,"bootweb uImage load/entry address mismatch");
    if(p[28]!=0x11u||p[29]!=0x16u||p[30]!=0x01u||p[31]!=0x00u)
        return bw_fail(error,"bootweb uImage is not a standalone ARM64 U-Boot image");
    if(!uimage_name_has(p,"bootweb"))return bw_fail(error,"uImage name is not a bootweb image");
    if((li->layout!=BW_LAYOUT_F7005&&uimage_name_has(p,"f7005"))||
       (li->layout!=BW_LAYOUT_SG350H&&uimage_name_has(p,"sg350h"))||
       (li->layout!=BW_LAYOUT_D840L&&uimage_name_has(p,"d840l")))
        return bw_fail(error,"bootweb image was built for another board");
    bw_copy(head,p,64);bw_zero(head+4,4);
    if(bw_crc32(head,64)!=bw_be32(p+4))return bw_fail(error,"bootweb uImage header CRC mismatch");
    if(bw_crc32(p+64,n-64)!=bw_be32(p+24))return bw_fail(error,"bootweb uImage data CRC mismatch");
    bw_zero(&r,sizeof(r));r.kind=BW_BOOTWEB;r.layout=li->layout;r.package_bytes=n;
    m.off=0;m.len=n;
    span(&r.writes[0],p,m,"bootweb",li->bootweb_offset,li->bootweb_capacity);
    r.count=1;
    bw_sha256(p,n,r.package_sha256);
    bw_copy(out,&r,sizeof(r));return 0;
}
/* SG350H raw initramfs FIT: written directly at kernel1 offset 0. The bootcmd
 * uses `bootm 0x90000000` for this shape; no vendor slot header is added. */
static int fit_initramfs_validate(const uint8_t *p,size_t n,const struct bw_layout_info *li,
                                  struct bw_result *out,char error[BW_ERROR_SIZE]) {
    struct member m;struct bw_result r;
    const uint8_t *dtb;size_t dtb_len;
    if(n<4u||n>li->kernel_max)return bw_fail(error,"initramfs FIT length outside kernel1 limits");
    if(bw_be32(p)!=0xd00dfeedu)return bw_fail(error,"initramfs FIT magic mismatch");
    if(bw_fit_check(p,n,error))return -1;
    if(bw_fit_dtb(p,n,&dtb,&dtb_len,error))return -1;
    if(bw_fdt_layout(dtb,dtb_len,li->layout,error))return -1;
    bw_zero(&r,sizeof(r));r.kind=BW_SYSTEM;r.layout=li->layout;r.package_bytes=n;
    m.off=0;m.len=n;
    span(&r.writes[0],p,m,li->root_name,li->kernel_offset,li->kernel_capacity);
    r.count=1;
    bw_sha256(p,n,r.package_sha256);
    bw_copy(out,&r,sizeof(r));return 0;
}
/* Legacy SG350H initramfs slot: 480-byte vendor header + FIT, no rootfs. Kept
 * for already-built slot images; raw FIT above is the preferred Stage 1 path. */
static int slot_validate(const uint8_t *p,size_t n,const struct bw_layout_info *li,
                         struct bw_result *out,char error[BW_ERROR_SIZE]) {
    static const uint8_t magic[16]={0x99,0x99,0x99,0x99,0x44,0x44,0x44,0x44,
                                    0x55,0x55,0x55,0x55,0xaa,0xaa,0xaa,0xaa};
    struct member m;struct bw_result r;size_t fit_off,fit_size,fit_total;
    const uint8_t *dtb;size_t dtb_len;
    if(n<0x1e0u+8u||n>li->kernel_max)return bw_fail(error,"initramfs slot length outside kernel1 limits");
    if(!bw_equal(p,magic,sizeof(magic)))return bw_fail(error,"initramfs slot magic mismatch");
    if(bw_le32(p+0x50)!=1u)return bw_fail(error,"initramfs slot flag unsupported");
    fit_total=bw_le32(p+0x54);fit_size=bw_le32(p+0x58);fit_off=bw_le32(p+0x5c);
    if(fit_off!=0x1e0u||!fit_size||fit_size>n-fit_off)
        return bw_fail(error,"initramfs slot FIT offset/size invalid");
    if(fit_total!=0x1e0u+((fit_size+15u)&~15u)||n!=fit_total)
        return bw_fail(error,"initramfs slot length/padding mismatch");
    if(bw_le32(p+0x60)!=bw_crc32(p+fit_off,fit_size))
        return bw_fail(error,"initramfs slot FIT CRC mismatch");
    if(bw_le32(p+0x64)||bw_le32(p+0x6c))
        return bw_fail(error,"initramfs slot must not carry a rootfs");
    if(bw_le32(p+0x110)!=bw_crc32(p+0x14,0x110u-0x14u))
        return bw_fail(error,"initramfs slot header CRC mismatch");
    if(bw_fit_check(p+fit_off,fit_size,error))return -1;
    if(bw_fit_dtb(p+fit_off,fit_size,&dtb,&dtb_len,error))return -1;
    if(bw_fdt_layout(dtb,dtb_len,li->layout,error))return -1;
    bw_zero(&r,sizeof(r));r.kind=BW_SYSTEM;r.layout=li->layout;r.package_bytes=n;
    m.off=0;m.len=n;
    span(&r.writes[0],p,m,li->root_name,li->kernel_offset,li->kernel_capacity);
    r.count=1;
    bw_sha256(p,n,r.package_sha256);
    bw_copy(out,&r,sizeof(r));return 0;
}
static int validate(const void *v,size_t n,const char *base,uint32_t layout,struct bw_result *out,char error[BW_ERROR_SIZE],int check_base) {
    const uint8_t *p=v;struct member m[4];struct bw_result r;size_t end=n;int system;
    const struct bw_layout_info *li;char dir[64],control[40];
    if(error)error[0]=0;
    if(!p||!out||!error)return -1;
    bw_zero(out,sizeof(*out));bw_zero(m,sizeof(m));bw_zero(&r,sizeof(r));
    li=bw_layout_info(layout);
    if(!li)return bw_fail(error,"unsupported partition layout id");
    if(check_base&&(!base||!bw_hex64(base)||!li->base_sha256[0]||!bw_string(base,li->base_sha256)))
        return bw_fail(error,"unknown/unadapted installed U-Boot code base");
    /* A single legacy uImage is the bootweb self-update payload, never a tar. */
    if(n>=64&&bw_be32(p)==0x27051956u)return bootweb_image(p,n,li,out,error);
    if(n<1536||n>BW_MAX_UPLOAD)return bw_fail(error,"upload length outside fixed limits");
    if(li->pkg_mode==BW_PKG_INITRAMFS_SLOT) {
        if(n>=4&&bw_be32(p)==0xd00dfeed)return fit_initramfs_validate(p,n,li,out,error);
        return slot_validate(p,n,li,out,error);
    }
    dirname(dir,li->board);
    system=bw_equal(p,dir,length(dir));
    if(system&&fwtool(p,n,layout,&end,error))return -1;
    if(tar(p,end,system,dir,li->root_name,m,error))return -1;
    r.kind=BW_SYSTEM;r.layout=layout;r.package_bytes=n;
    /* F7005 is covered by secure boot, so no U-Boot payload is accepted. */
    if(!system)return bw_fail(error,"U-Boot updates are not supported");
    if(system) {
        size_t at=0;const char *pre="BOARD=",*b=li->board;
        int root_ubi,root_sqfs;
        while(*pre)control[at++]=*pre++;while(*b)control[at++]=*b++;control[at++]='\n';control[at]=0;
        if(!text(p+m[0].off,m[0].len,control))return bw_fail(error,"wrong system CONTROL board");
        /* A stock sysupgrade.bin carries a raw squashfs "root"; the released
         * recovery package carries a prebuilt UBI container. Both are accepted:
         * bw_execute() streams rootfs.ubi PEB by PEB while writing. */
        root_ubi=m[3].len>=4&&bw_be32(p+m[3].off)==0x55424923u;
        root_sqfs=m[3].len>=4&&bw_equal(p+m[3].off,"hsqs",4);
        if(!root_ubi&&!root_sqfs)
            return bw_fail(error,"root is neither a UBI image nor squashfs");
        if(root_ubi&&(m[3].len<BW_ERASE_SIZE||(m[3].len&(BW_ERASE_SIZE-1u))))
            return bw_fail(error,"rootfs.ubi is not a PEB-aligned UBI image");
        r.root_generated=root_sqfs?1u:0u;
        r.root_source_offset=m[3].off;
        r.root_source_length=m[3].len;
        if(m[1].len>li->kernel_max||m[3].len>li->root_capacity)
            return bw_fail(error,"image exceeds fixed partition capacity");
        if(kernel(p+m[1].off,m[1].len,error))return -1;
        if(!m[2].len) {
            /* Stock sysupgrade-tar.sh carries kernel+root only. For a FIT the
             * DTB is embedded in the kernel container; extract it so the same
             * partition-table validation still runs. */
            const uint8_t *dtb;size_t dtb_len;
            if(bw_be32(p+m[1].off)!=0xd00dfeed)
                return bw_fail(error,"missing dtb member");
            if(bw_fit_dtb(p+m[1].off,m[1].len,&dtb,&dtb_len,error))return -1;
            m[2].off=(size_t)(dtb-p);m[2].len=dtb_len;
        }
        if(bw_fdt_layout(p+m[2].off,m[2].len,layout,error))return -1;
        /* No on-flash DTB slot: the DTB member (or the FIT's flat_dt image) is
         * only the layout gate. Writes are root (whole 233 MiB ubi partition)
         * and kernel (16 MiB @0x700000). */
        span(&r.writes[0],p,m[3],li->root_name,li->root_offset,li->root_capacity);
        span(&r.writes[1],p,m[1],"kernel",li->kernel_offset,li->kernel_capacity);r.count=2;
        if(r.root_generated) {
            /* Show the real write size in the confirmation plan; the UBI
             * stream itself is built at execute time. */
            r.writes[0].length=bw_ubi_length(m[3].len,
                                             li->root_capacity/BW_ERASE_SIZE);
            r.writes[0].data_offset=0;
            bw_zero(r.writes[0].sha256,sizeof(r.writes[0].sha256));
        }
    }
    bw_sha256(p,n,r.package_sha256);bw_copy(out,&r,sizeof(r));return 0;
}
int bw_validate(const void *v,size_t n,const char *base,uint32_t layout,struct bw_result *out,char error[BW_ERROR_SIZE]) {
    return validate(v,n,base,layout,out,error,1);
}
/* Runtime upload/confirm path: the U-Boot fingerprint was already classified at
 * the entry gate and shown on the page, so package validation only checks the
 * package structure and target layout. */
int bw_validate_runtime(const void *v,size_t n,uint32_t layout,struct bw_result *out,char error[BW_ERROR_SIZE]) {
    return validate(v,n,0,layout,out,error,0);
}
