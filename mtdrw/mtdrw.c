// SPDX-License-Identifier: GPL-2.0-only
/*
 * mtdrw - read/write/erase/info helper for raw MTD character devices.
 *
 *   usage: mtdrw <erase|write|read|info> <dev> [off] [len] [file]
 *
 *     info  <dev>                     dump MEMGETINFO
 *     read  <dev> <off> <len> <file>  copy an MTD range into a file
 *     write <dev> <off> <len> <file>  copy a file into an MTD range
 *     erase <dev> <off> <len>         MEMERASE, off/len erase-block aligned
 *
 * `write` does not erase first: erase, then write.  Offsets and lengths
 * accept 0x-prefixed hex as well as decimal because xparse() uses base 0.
 *
 * Statically linked against the OpenWrt aarch64 musl toolchain; see
 * build.sh.  It is used on the board where only busybox is available and
 * no fw_printenv/nandwrite exists.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <sys/ioctl.h>
#include <mtd/mtd-user.h>

#define CHUNK 65536

static unsigned long xparse(const char *s)
{
	char *end;
	unsigned long v;

	errno = 0;
	v = strtoul(s, &end, 0);
	if (errno || *end) {
		fprintf(stderr, "bad number '%s'\n", s);
		exit(2);
	}
	return v;
}

static int op_dev(const char *dev)
{
	int fd = open(dev, O_RDWR);

	if (fd < 0) {
		fprintf(stderr, "open %s: %s\n", dev, strerror(errno));
		exit(3);
	}
	return fd;
}

static int do_read(const char *dev, unsigned long off, unsigned long len,
		   const char *dest)
{
	char buf[CHUNK];
	unsigned long done = 0;
	int fd;
	FILE *fp;

	fd = open(dev, O_RDONLY);
	if (fd < 0) {
		perror("open");
		return 1;
	}
	if (lseek(fd, (off_t)off, SEEK_SET) != (off_t)off) {
		perror("lseek");
		return 1;
	}
	fp = fopen(dest, "wb");
	if (!fp) {
		perror("fopen dest");
		return 1;
	}
	while (done < len) {
		size_t want = len - done < CHUNK ? len - done : CHUNK;
		ssize_t n = read(fd, buf, want);

		if (n > 0) {
			if (fwrite(buf, 1, n, fp) != (size_t)n) {
				perror("fwrite");
				return 1;
			}
			done += n;
		} else {
			fprintf(stderr, "read at 0x%lx: %s\n", done + off,
				n ? strerror(errno) : "EOF");
			return 1;
		}
	}
	printf("read 0x%lx bytes at 0x%lx -> %s\n", len, off, dest);
	fclose(fp);
	close(fd);
	return 0;
}

static int do_write(const char *dev, unsigned long off, unsigned long len,
		    const char *src)
{
	char buf[CHUNK];
	unsigned long done = 0;
	int fd;
	FILE *fp;

	fd = op_dev(dev);
	fp = fopen(src, "rb");
	if (!fp) {
		fprintf(stderr, "open %s: %s\n", src, strerror(errno));
		return 1;
	}
	if (lseek(fd, (off_t)off, SEEK_SET) != (off_t)off) {
		perror("lseek");
		return 1;
	}
	while (done < len) {
		size_t want = len - done < CHUNK ? len - done : CHUNK;
		size_t got = fread(buf, 1, want, fp);
		ssize_t n;

		if (!got) {
			fprintf(stderr, "short read from file at %lu\n", done);
			return 1;
		}
		n = write(fd, buf, got);
		if (n != (ssize_t)got) {
			fprintf(stderr,
				"write at 0x%lx: %s (wrote %zd of %zu)\n",
				done + off, n < 0 ? strerror(errno) : "short",
				n, got);
			return 1;
		}
		done += got;
	}
	printf("wrote 0x%lx bytes at 0x%lx from %s\n", len, off, src);
	fclose(fp);
	close(fd);
	return 0;
}

int main(int argc, char **argv)
{
	struct mtd_info_user info;
	const char *cmd;
	int fd;

	if (argc <= 1) {
		fprintf(stderr,
			"usage: %s <erase|write|read|info> <dev> [off] [len] [file]\n",
			argv[0]);
		return 1;
	}
	cmd = argv[1];

	if (!strcmp(cmd, "info")) {
		fd = open(argv[2], O_RDONLY);
		if (fd < 0) {
			perror("open");
			return 1;
		}
		if (ioctl(fd, MEMGETINFO, &info) < 0) {
			perror("MEMGETINFO");
			return 1;
		}
		printf("type=%u flags=0x%x size=0x%llx erasesize=0x%x writesize=0x%x oobsize=0x%x\n",
		       info.type, info.flags, (unsigned long long)info.size,
		       info.erasesize, info.writesize, info.oobsize);
		close(fd);
		return 0;
	}

	if (!strcmp(cmd, "erase")) {
		unsigned long off = xparse(argv[3]);
		unsigned long len = xparse(argv[4]);
		unsigned long cur = 0;

		fd = op_dev(argv[2]);
		if (ioctl(fd, MEMGETINFO, &info) < 0) {
			perror("MEMGETINFO");
			return 1;
		}
		if (off % info.erasesize || len % info.erasesize) {
			fprintf(stderr,
				"offset/len not erase-block aligned (erasesize=0x%x)\n",
				info.erasesize);
			return 1;
		}
		if (off + len > info.size) {
			fprintf(stderr, "range exceeds device size\n");
			return 1;
		}
		while (cur < len) {
			struct erase_info_user ei;

			ei.start = off + cur;
			ei.length = info.erasesize;
			if (ioctl(fd, MEMERASE, &ei) < 0) {
				fprintf(stderr, "MEMERASE at 0x%lx: %s\n",
					(unsigned long)ei.start, strerror(errno));
				return 1;
			}
			cur += info.erasesize;
		}
		printf("erased 0x%lx bytes at 0x%lx\n", len, off);
		close(fd);
		return 0;
	}

	if (!strcmp(cmd, "write"))
		return do_write(argv[2], xparse(argv[3]), xparse(argv[4]),
				argv[5]);

	if (!strcmp(cmd, "read"))
		return do_read(argv[2], xparse(argv[3]), xparse(argv[4]),
			       argv[5]);

	fprintf(stderr, "unknown cmd %s\n", cmd);
	return 1;
}
