#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <sys/reboot.h>
#include <sys/types.h>
#include <sys/sysmacros.h>

#define ENV_OFF 0x280000u
#define BOOTWEB_OFF 0x1c0000u

static void msg(const char *s){ write(1,s,strlen(s)); }
static int run(char *const argv[]){
    pid_t p=fork();
    if(p==0){ execv(argv[0],argv); _exit(127); }
    if(p<0) return -1;
    int st=0; if(waitpid(p,&st,0)<0) return -1;
    return WIFEXITED(st)?WEXITSTATUS(st):-1;
}
static int find_mtd(const char *want, char *dev, size_t n){
    FILE *f=fopen("/proc/mtd","r"); char line[256];
    if(!f){ perror("open /proc/mtd"); return -1; }
    while(fgets(line,sizeof(line),f)){
        int idx; unsigned size,esz; char name[64];
        if(sscanf(line,"mtd%d: %x %x \"%63[^\"]\"",&idx,&size,&esz,name)==4){
            if(!strcmp(name,want)){
                snprintf(dev,n,"/dev/mtd%d",idx);
                printf("%s -> %s size=0x%x erasesize=0x%x\n",want,dev,size,esz);
                fclose(f); return 0;
            }
        }
    }
    fclose(f); return -1;
}
static int same_file(const char *a,const char *b,size_t len){
    int fa=open(a,O_RDONLY),fb=open(b,O_RDONLY);
    if(fa<0||fb<0){ if(fa>=0)close(fa); if(fb>=0)close(fb); return 0; }
    unsigned char x[65536],y[65536]; size_t left=len;
    while(left){
        size_t want=left<sizeof(x)?left:sizeof(x);
        ssize_t ra=read(fa,x,want), rb=read(fb,y,want);
        if(ra!=(ssize_t)want||rb!=(ssize_t)want||memcmp(x,y,want)){ close(fa);close(fb);return 0; }
        left-=want;
    }
    close(fa);close(fb);return 1;
}
static int write_one(const char *dev,unsigned off,unsigned len,const char *file){
    unsigned erlen=(len+0x1ffffu)&~0x1ffffu;
    char er[32],of[32],ln[32],el[32];
    snprintf(er,sizeof(er),"0x%x",off); snprintf(of,sizeof(of),"0x%x",off);
    snprintf(ln,sizeof(ln),"0x%x",len); snprintf(el,sizeof(el),"0x%x",erlen);
    char *ea[]={"/mtdrw","erase",(char*)dev,er,el,NULL};
    char *wa[]={"/mtdrw","write",(char*)dev,of,ln,(char*)file,NULL};
    char *ra[]={"/mtdrw","read",(char*)dev,of,ln,"/tmp/verify.bin",NULL};
    if(run(ea)){ printf("erase failed %s @0x%x\n",dev,off); return -1; }
    if(run(wa)){ printf("write failed %s @0x%x\n",dev,off); return -1; }
    if(run(ra)){ printf("readback failed %s @0x%x\n",dev,off); return -1; }
    if(!same_file(file,"/tmp/verify.bin",len)){ printf("verify mismatch %s @0x%x\n",dev,off); return -1; }
    printf("write+verify ok %s @0x%x len=0x%x\n",dev,off,len);
    return 0;
}
static unsigned file_size(const char *p){ struct stat st; return stat(p,&st)?0:(unsigned)st.st_size; }
int main(void){
    mkdir("/proc",0755); mkdir("/sys",0755); mkdir("/dev",0755); mkdir("/tmp",01777);
    mount("proc","/proc","proc",0,NULL);
    mount("sysfs","/sys","sysfs",0,NULL);
    mount("devtmpfs","/dev","devtmpfs",0,NULL);
    for(int i=0;i<6;i++){ char p[32]; snprintf(p,sizeof(p),"/dev/mtd%d",i); if(access(p,F_OK)) mknod(p,S_IFCHR|0600,makedev(90,i)); }
    msg("== f7005 kexec 5-partition writer ==\n");
    int fd=open("/proc/mtd",O_RDONLY); if(fd>=0){ char b[2048]; int n=read(fd,b,sizeof(b)-1); if(n>0){b[n]=0; msg("--- /proc/mtd ---\n"); msg(b);} close(fd); }
    char ub[32], others[32];
    if(find_mtd("u-boot",ub,sizeof(ub))){ msg("FAIL: no u-boot mtd\n"); sleep(5); reboot(RB_AUTOBOOT); return 1; }
    if(find_mtd("others",others,sizeof(others))){ msg("FAIL: no others mtd\n"); sleep(5); reboot(RB_AUTOBOOT); return 1; }
    for(int i=0;i<5;i++){
        char p[64], b[32];
        snprintf(p,sizeof(p),"/sys/class/mtd/mtd%d/flags",i);
        int f=open(p,O_RDONLY);
        if(f>=0){ int n=read(f,b,sizeof(b)-1); if(n>0){ b[n]=0; printf("mtd%d flags=%s",i,b); } close(f); }
    }
    if(!access("/do-env-test",F_OK)){
        unsigned elen=file_size("/env.bin");
        printf("env size=%u\n",elen);
        if(!elen||write_one(ub,ENV_OFF,elen,"/env.bin")){ msg("FAIL env-test\n"); sleep(5); reboot(RB_AUTOBOOT); return 1; }
        sync(); msg("ENV TEST OK, rebooting\n"); sleep(2); reboot(RB_AUTOBOOT); return 0;
    }
    if(!access("/do-write",F_OK)){
        unsigned blen=file_size("/bootweb.img"), elen=file_size("/env.bin");
        printf("bootweb size=%u env size=%u\n",blen,elen);
        if(!blen||!elen){ msg("FAIL: missing payload\n"); sleep(5); reboot(RB_AUTOBOOT); return 1; }
        if(write_one(others,BOOTWEB_OFF,blen,"/bootweb.img")){ msg("FAIL bootweb\n"); sleep(5); reboot(RB_AUTOBOOT); return 1; }
        if(write_one(ub,ENV_OFF,elen,"/env.bin")){ msg("FAIL env\n"); sleep(5); reboot(RB_AUTOBOOT); return 1; }
        sync(); msg("ALL OK, rebooting\n"); sleep(2); reboot(RB_AUTOBOOT); return 0;
    }
    msg("TEST OK: diagnostic kernel, writable mtd, no write requested\n");
    sleep(3); reboot(RB_AUTOBOOT); return 0;
}
