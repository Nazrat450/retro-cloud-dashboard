/*
*   Retro Cloud sync for the 3DS, built into Rosalina (Luma3DS's background sysmodule).
*
*   Rosalina starts with the console on every boot (including the return from DS / GBA games, which run in DS
*   mode), so this needs no app to be opened. While the 3DS is awake and on Wi-Fi it connects OUT to the mini PC
*   about once a minute (and straight after waking up), answers the bridge's file requests on the SD card, then
*   disconnects. All sync decisions are made by the bridge on the mini PC; this side only lists, reads and writes
*   files. Keeping the connection short matters: Rosalina refuses sleep while sockets are in use, so this module
*   tells it to allow sleep and abandons a session the moment the console wants to sleep.
*
*   Away from home (protocol 10): with /retrocloud/hub.txt on the SD card (made by the dashboard's "Add a 3DS"), the
*   module looks the mini PC up by name, connects with TLS through the 3DS's own SSL service (ssl:C), trusts only
*   /retrocloud/ca.der for it, and adds its id and key to the greeting. Without that file, nothing changes: the mini PC
*   on the home network, as before.
*
*   Protocol (lines end in \n; the 3DS speaks first):
*     3DS -> HELLO RC3DS <protocol version> <running title id, hex, 0 if none> <1 if just booted/woke> [<id> <key>]
*     hub -> LIST <path>         3DS -> OK, then "<d|f>\t<size>\t<mtime>\t<name>" lines, then "."
*     hub -> STAT <path>         3DS -> OK <d|f> <size> <mtime>  |  NONE
*     hub -> GET <path>          3DS -> OK <size> + bytes        |  ERR <why>
*     hub -> READ <offset> <length> <path>   part of a file (headers, banners)   3DS -> OK <n> + bytes | ERR
*     hub -> PUT <path> <size> + bytes   (written to <path>.rctmp; the old file moved aside as .rcold until it is in)   3DS -> OK | ERR <why>
*     hub -> DEL <path> | MKDIR <path>   3DS -> OK | ERR
*     hub -> RMDIR <path>                a folder and everything in it (protocol 17; never the SD card's root or the
*                                        system's folders: /Nintendo 3DS, /luma, /retrocloud, /3ds, ...)   3DS -> OK | ERR <why>
*     hub -> FREE                        3DS -> OK <free bytes on the SD card>
*     hub -> TITLES                      3DS -> OK, then "<title id>\t<sd|card|nand>\t<size>" lines, then "."
*                                        (games and DSiWare only: no updates, DLC or system titles)
*     hub -> SMDH <title id> <sd|card|nand>   3DS -> OK <size> + the title's icon/name file  |  ERR
*     hub -> INSTALL <size> [nand] + a CIA's bytes    installed through AM (SD card, or system memory for DS-mode titles)
*                                                    3DS -> OK | ERR <stage> <result>
*     hub -> UNINSTALL <title id>              removes an SD title (only Retro Cloud's own forwarders are asked for)
*     hub -> UPDATES                     3DS -> OK, then "<title id>\t<version>\t<size>" lines (SD updates and DLC), then "."
*     hub -> VCREAD <title id> <media> <offset> <length>    a GBA Virtual Console title's save container (protocol 12)
*                                        3DS -> OK <container size> <length> + bytes | ERR <result>
*     hub -> VCWRITE <title id> <media> <offset> <length> <cmac offset> <sha256> + bytes   a save into a slot, then
*                                        the slot's CMAC made by FS for this console     3DS -> OK | ERR <result>
*     hub -> SLIST <title id> <media>                 a 3DS game's save data: "<d|f>\t<size>\t<path>" lines, then "."
*     hub -> SGET <title id> <media> <path>           3DS -> OK <size> + bytes
*     hub -> SPUT <title id> <media> <size> <path> + bytes   written and committed      3DS -> OK | ERR <result>
*     hub -> SDEL <title id> <media> <path>           deleted and committed
*     hub -> SINFO <title id> <media>                 the save's format: OK <total size> <folders> <files> <duplicate data>
*     hub -> DSCART                      the DS game card in the slot and its save chip (protocol 14; read only)
*                                        3DS -> OK <game code> <class> <type> <jedec> <status> <title> | NONE | ERR <why>
*     hub -> DSREAD <type> <offset> <length>   that much of the game card's save      3DS -> OK <length> + bytes | ERR
*     hub -> DSWRITE <type> <SD path>    a whole save (PUT on the SD card first) onto the game card's chip (protocol 15;
*                                        from 16 only the pages that differ, with "P <bytes>" progress lines);
*                                        the console won't sleep until it's done     3DS -> P lines, OK <written> <pages> | ERR <why>
*   Save commands refuse the game that is running right now (ERR running): its save is open.
*   Failures carry the system's result code in hex, so the bridge can log exactly what went wrong.
*     hub -> NOTE <title>\t<text>        HOME Menu notification           3DS -> OK
*     hub -> STATUS <text>               shown in the Rosalina menu       3DS -> OK
*     hub -> BYE <seconds>               next check-in                    (3DS disconnects)
*   mtime is the SD card's file time (console local time) as UNIX seconds, the same value ftpd reports.
*
*   SPDX-License-Identifier: GPL-3.0-or-later
*/

#include <3ds.h>
#include <arpa/inet.h>
#include <poll.h>
#include <stdarg.h>
#include <string.h>
#include "fmt.h"      // Rosalina's own small sprintf: newlib's printf/scanf would add ~60 KB to the module
#include "memory.h"   // xstrtoul / xstrtoull
#include "utils.h"
#include "minisoc.h"
#include "sock_util.h"
#include "menu.h"
#include "draw.h"
#include "ifile.h"
#include "pmdbgext.h"
#include "csvc.h"     // svcControlService: a session to FS's PXI service, for GBA Virtual Console saves
#include "retrocloud.h"

#define RC_CONFIG_PATH  "/luma/retrocloud.txt"
#define RC_IO_TIMEOUT   15000   // ms without progress before a session is dropped
#define RC_POLL_SLICE   250     // ms; how quickly a sleep request ends a session

extern s32 miniSocRefCount;

static MyThread rcThread;
static u8 CTR_ALIGN(8) rcThreadStack[0x2000];

static LightEvent rcKick;                // "sync now" / just woke up
static volatile bool rcAbort, rcSocActive, rcWoke = true;
static int rcSock = -1;
static FS_Archive rcArch;

static u32 rcHubIp = 0;                 // the hub on the home network: hub= in /luma/retrocloud.txt (the dashboard's SD card files)
static u16 rcHubPort = 5010;
static bool rcEnabled = true;
static u32 rcInterval = 60;              // seconds between check-ins; the hub can change it with BYE

static char rcStatus[64] = "Starting";
static char rcHubStatus[64] = "";
static u64 rcLastSync;                   // osGetTime() of the last finished session

static u8 rcBuf[0x1000];   // small on purpose: Rosalina's memory is tight; transfers just take more round trips
static char rcLine[1100];
static char rcOut[1100];
static u16 rcPath16[2][512];
static FS_DirectoryEntry rcEntry;

static void rcSetStatus(const char *s)
{
    strncpy(rcStatus, s, sizeof(rcStatus) - 1);
}

// ---------------------------------------------------------------- config (/luma/retrocloud.txt)

static void rcLoadConfig(void)
{
    IFile f;
    char cfg[256] = {0};
    u64 total = 0;
    if (R_FAILED(IFile_Open(&f, ARCHIVE_SDMC, fsMakePath(PATH_EMPTY, ""), fsMakePath(PATH_ASCII, RC_CONFIG_PATH), FS_OPEN_READ)))
        return;
    IFile_Read(&f, &total, cfg, sizeof(cfg) - 1);
    IFile_Close(&f);
    cfg[total] = 0;

    char *line = cfg;
    while (*line)
    {
        char *end = line + strcspn(line, "\r\n");
        char *next = *end ? end + 1 : end;
        *end = 0;
        bool ok = false;
        if (strncmp(line, "hub=", 4) == 0)
        {
            u32 ip = 0;
            char *q = line + 4;
            int parts = 0;
            for (; parts < 4; parts++)
            {
                char *after = q;
                u32 v = xstrtoul(q, &after, 10, false, &ok);
                if (!ok || after == q || v > 255)
                    break;
                ip = (ip << 8) | v;
                q = after;
                if (parts < 3 && *q++ != '.')
                    break;
            }
            if (parts == 4)
                rcHubIp = ip;
        }
        else if (strncmp(line, "port=", 5) == 0)
        {
            u32 v = xstrtoul(line + 5, NULL, 10, false, &ok);
            if (ok && v > 0 && v < 65536)
                rcHubPort = (u16)v;
        }
        else if (strncmp(line, "enabled=", 8) == 0)
        {
            u32 v = xstrtoul(line + 8, NULL, 10, false, &ok);
            if (ok)
                rcEnabled = v != 0;
        }
        line = next;
    }
}

static void rcSaveConfig(void)
{
    IFile f;
    u64 total = 0;
    char cfg[128];
    int n = sprintf(cfg, "hub=%lu.%lu.%lu.%lu\nport=%u\nenabled=%d\n",
                    (rcHubIp >> 24) & 0xFF, (rcHubIp >> 16) & 0xFF, (rcHubIp >> 8) & 0xFF, rcHubIp & 0xFF,
                    rcHubPort, rcEnabled ? 1 : 0);
    if (R_FAILED(IFile_Open(&f, ARCHIVE_SDMC, fsMakePath(PATH_EMPTY, ""), fsMakePath(PATH_ASCII, RC_CONFIG_PATH),
                            FS_OPEN_CREATE | FS_OPEN_WRITE)))
        return;
    IFile_SetSize(&f, 0);
    IFile_Write(&f, &total, cfg, n, FS_WRITE_FLUSH);
    IFile_Close(&f);
}

// ---------------------------------------------------------------- away from home: /retrocloud/hub.txt, TLS via ssl:C

#define RC_HUB_PATH "/retrocloud/hub.txt"
#define RC_CA_PATH  "/retrocloud/ca.der"
#define RC_WOULDBLOCK 0xD840B802u   // ssl:C on a non-blocking socket with nothing to read or no room to write

extern Handle miniSocHandle;   // minisoc's soc:U session (apply.py makes it visible)

static bool rcKeyed;           // hub.txt found: name lookup, TLS, id and key in the greeting
static char rcHost[96], rcDevId[24], rcKey[72];
static Handle rcSslServ, rcSslConn;   // ssl:C: one session for set-up, one bound to the connection
static u32 rcSslCtx, rcRootChain;     // 0 = none
static u8 rcIn[256];                  // what was read but not used yet (one IPC per byte would be very slow)
static size_t rcInPos, rcInLen;
static u8 CTR_ALIGN(4) rcAddrInfo[0x130];   // one name lookup result (the 3DS's addrinfo)

static void rcLoadHub(void)
{
    IFile f;
    char cfg[384] = {0};
    u64 total = 0;
    rcKeyed = false;
    if (R_FAILED(IFile_Open(&f, ARCHIVE_SDMC, fsMakePath(PATH_EMPTY, ""), fsMakePath(PATH_ASCII, RC_HUB_PATH), FS_OPEN_READ)))
        return;
    IFile_Read(&f, &total, cfg, sizeof(cfg) - 1);
    IFile_Close(&f);
    cfg[total] = 0;
    bool tls = false, ok = false;
    for (char *line = cfg; *line;)
    {
        char *end = line + strcspn(line, "\r\n");
        char *next = *end ? end + 1 : end;
        *end = 0;
        if (strncmp(line, "host=", 5) == 0)      strncpy(rcHost, line + 5, sizeof(rcHost) - 1);
        else if (strncmp(line, "id=", 3) == 0)   strncpy(rcDevId, line + 3, sizeof(rcDevId) - 1);
        else if (strncmp(line, "key=", 4) == 0)  strncpy(rcKey, line + 4, sizeof(rcKey) - 1);
        else if (strncmp(line, "tls=1", 5) == 0) tls = true;
        else if (strncmp(line, "port=", 5) == 0)
        {
            u32 v = xstrtoul(line + 5, NULL, 10, false, &ok);
            if (ok && v > 0 && v < 65536)
                rcHubPort = (u16)v;
        }
        line = next;
    }
    rcKeyed = tls && rcHost[0] && rcDevId[0] && strlen(rcKey) >= 32;
}

// soc:U getaddrinfo (0x000F0106), as libctru sends it, for the first IPv4 address of a name
static bool rcLookup(const char *host, u32 *ip)
{
    u32 *cmdbuf = getThreadCommandBuffer();
    u32 *staticbufs = getThreadStaticBuffers();
    u32 saved[2] = { staticbufs[0], staticbufs[1] };
    u32 n = strlen(host) + 1;
    cmdbuf[0] = IPC_MakeHeader(0xF, 4, 6);
    cmdbuf[1] = n;
    cmdbuf[2] = 0;
    cmdbuf[3] = 0;
    cmdbuf[4] = sizeof(rcAddrInfo);
    cmdbuf[5] = IPC_Desc_StaticBuffer(n, 5);
    cmdbuf[6] = (u32)host;
    cmdbuf[7] = IPC_Desc_StaticBuffer(0, 6);
    cmdbuf[8] = 0;
    cmdbuf[9] = IPC_Desc_StaticBuffer(0, 7);
    cmdbuf[10] = 0;
    staticbufs[0] = IPC_Desc_StaticBuffer(sizeof(rcAddrInfo), 0);
    staticbufs[1] = (u32)rcAddrInfo;
    Result res = svcSendSyncRequest(miniSocHandle);
    staticbufs[0] = saved[0];
    staticbufs[1] = saved[1];
    if (R_FAILED(res) || R_FAILED((Result)cmdbuf[1]) || cmdbuf[2] != 0 || (s32)cmdbuf[3] < 1)
        return false;
    // the entry: flags, family, socktype, protocol, addrlen (5 x 4 bytes), 256-byte name, then the 3DS's sockaddr_in:
    // length, family, port (2), address (4, network order)
    if (*(s32 *)(rcAddrInfo + 4) != AF_INET)
        return false;
    const u8 *a = rcAddrInfo + 20 + 256 + 4;
    *ip = ((u32)a[0] << 24) | ((u32)a[1] << 16) | ((u32)a[2] << 8) | a[3];
    return true;
}

static Result rcSslSend(Handle h, u32 *cmdbuf)
{
    Result res = svcSendSyncRequest(h);
    return R_FAILED(res) ? res : (Result)cmdbuf[1];
}

// ssl:C DataTransfer: 0x15 read, 0x17 write. Returns bytes moved, or a failure result.
static Result rcSslData(void *buf, u32 len, bool write)
{
    u32 *cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(write ? 0x17 : 0x15, 2, 2);
    cmdbuf[1] = rcSslCtx;
    cmdbuf[2] = len;
    cmdbuf[3] = IPC_Desc_Buffer(len, write ? IPC_BUFFER_R : IPC_BUFFER_W);
    cmdbuf[4] = (u32)buf;
    Result res = rcSslSend(rcSslConn, cmdbuf);
    return R_FAILED(res) ? res : (Result)cmdbuf[2];
}

static void rcSslClose(void)
{
    u32 *cmdbuf;
    if (rcSslConn)
    {
        svcCloseHandle(rcSslConn);
        rcSslConn = 0;
    }
    if (rcSslCtx && rcSslServ)
    {
        cmdbuf = getThreadCommandBuffer();
        cmdbuf[0] = IPC_MakeHeader(0x1E, 1, 0);   // DestroyContext
        cmdbuf[1] = rcSslCtx;
        rcSslSend(rcSslServ, cmdbuf);
    }
    rcSslCtx = 0;
    if (rcRootChain && rcSslServ)
    {
        cmdbuf = getThreadCommandBuffer();
        cmdbuf[0] = IPC_MakeHeader(0x4, 1, 0);    // DestroyRootCertChain
        cmdbuf[1] = rcRootChain;
        rcSslSend(rcSslServ, cmdbuf);
    }
    rcRootChain = 0;
    if (rcSslServ)
    {
        svcCloseHandle(rcSslServ);
        rcSslServ = 0;
    }
}

// TLS over the connected socket: trust only the mini PC's own root (/retrocloud/ca.der), check its name, then make the
// socket non-blocking so reads can be bounded by socPoll like the plain connection's.
static bool rcSslOpen(void)
{
    u32 *cmdbuf;
    IFile f;
    u64 caLen = 0;
    if (!isServiceUsable("ssl:C") || R_FAILED(srvGetServiceHandle(&rcSslServ, "ssl:C")))
        return false;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x1, 0, 2);   // Initialize
    cmdbuf[1] = IPC_Desc_CurProcessId();
    if (R_FAILED(rcSslSend(rcSslServ, cmdbuf)))
        return false;
    if (R_FAILED(IFile_Open(&f, ARCHIVE_SDMC, fsMakePath(PATH_EMPTY, ""), fsMakePath(PATH_ASCII, RC_CA_PATH), FS_OPEN_READ)))
        return false;
    IFile_Read(&f, &caLen, rcBuf, sizeof(rcBuf));
    IFile_Close(&f);
    if (caLen == 0 || caLen >= sizeof(rcBuf))
        return false;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x3, 0, 0);   // CreateRootCertChain
    if (R_FAILED(rcSslSend(rcSslServ, cmdbuf)))
        return false;
    rcRootChain = cmdbuf[2];
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x5, 2, 2);   // AddTrustedRootCA
    cmdbuf[1] = rcRootChain;
    cmdbuf[2] = (u32)caLen;
    cmdbuf[3] = IPC_Desc_Buffer((u32)caLen, IPC_BUFFER_R);
    cmdbuf[4] = (u32)rcBuf;
    if (R_FAILED(rcSslSend(rcSslServ, cmdbuf)))
        return false;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x23, 1, 0);  // soc:U AddGlobalSocket: lets ssl:C use our socket
    cmdbuf[1] = (u32)rcSock;
    if (R_FAILED(rcSslSend(miniSocHandle, cmdbuf)))
        return false;
    u32 n = strlen(rcHost) + 1;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x2, 3, 2);   // CreateContext: verify the certificate and its name (default options)
    cmdbuf[1] = (u32)rcSock;
    cmdbuf[2] = 0;
    cmdbuf[3] = n;
    cmdbuf[4] = IPC_Desc_Buffer(n, IPC_BUFFER_R);
    cmdbuf[5] = (u32)rcHost;
    if (R_FAILED(rcSslSend(rcSslServ, cmdbuf)))
        return false;
    rcSslCtx = cmdbuf[2];
    if (R_FAILED(srvGetServiceHandle(&rcSslConn, "ssl:C")))
        return false;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x12, 1, 2);  // InitializeConnectionSession
    cmdbuf[1] = rcSslCtx;
    cmdbuf[2] = IPC_Desc_CurProcessId();
    if (R_FAILED(rcSslSend(rcSslConn, cmdbuf)))
        return false;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x18, 2, 0);  // SetRootCertChain
    cmdbuf[1] = rcSslCtx;
    cmdbuf[2] = rcRootChain;
    if (R_FAILED(rcSslSend(rcSslConn, cmdbuf)))
        return false;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x13, 1, 0);  // StartConnection: the handshake
    cmdbuf[1] = rcSslCtx;
    if (R_FAILED(rcSslSend(rcSslConn, cmdbuf)))
        return false;
    cmdbuf = getThreadCommandBuffer();
    cmdbuf[0] = IPC_MakeHeader(0x13, 3, 2);  // soc:U fcntl(F_SETFL, O_NONBLOCK)
    cmdbuf[1] = (u32)rcSock;
    cmdbuf[2] = 4;
    cmdbuf[3] = 4;
    cmdbuf[4] = IPC_Desc_CurProcessId();
    return R_SUCCEEDED(rcSslSend(miniSocHandle, cmdbuf));
}

// ---------------------------------------------------------------- socket helpers (all with timeouts)

static bool rcWait(int events)
{
    for (int waited = 0; waited < RC_IO_TIMEOUT; waited += RC_POLL_SLICE)
    {
        if (rcAbort || preTerminationRequested)
            return false;
        struct pollfd pfd = { .fd = rcSock, .events = events, .revents = 0 };
        int r = socPoll(&pfd, 1, RC_POLL_SLICE);
        if (r < 0)
            return false;
        if (r > 0)
            return (pfd.revents & (POLLERR | POLLHUP)) == 0 || (pfd.revents & events) != 0;
    }
    return false;
}

static bool rcSendAll(const void *data, size_t len)
{
    const u8 *p = (const u8 *)data;
    while (len > 0)
    {
        if (!rcWait(POLLOUT))
            return false;
        u32 chunk = len > 0x2000 ? 0x2000 : len;
        ssize_t n;
        if (rcSslCtx)
        {
            Result r = rcSslData((void *)p, chunk, true);
            if ((u32)r == RC_WOULDBLOCK)
                continue;
            n = R_FAILED(r) ? -1 : r;
        }
        else
            n = socSend(rcSock, p, chunk, 0);
        if (n <= 0)
            return false;
        p += n;
        len -= n;
    }
    return true;
}

// Up to `len` bytes: what's left in the read buffer first, else one read from the connection (TLS or plain).
static ssize_t rcRecvSome(void *data, size_t len)
{
    if (rcInPos < rcInLen)
    {
        size_t n = rcInLen - rcInPos < len ? rcInLen - rcInPos : len;
        memcpy(data, rcIn + rcInPos, n);
        rcInPos += n;
        return n;
    }
    for (;;)
    {
        if (rcSslCtx)
        {
            Result r = rcSslData(data, len, false);   // TLS may already hold decrypted data: ask first, then wait
            if ((u32)r != RC_WOULDBLOCK)
                return R_FAILED(r) ? -1 : r;
        }
        if (!rcWait(POLLIN))
            return -1;
        if (!rcSslCtx)
            return socRecv(rcSock, data, len, 0);
    }
}

static bool rcRecvAll(void *data, size_t len)
{
    u8 *p = (u8 *)data;
    while (len > 0)
    {
        ssize_t n = rcRecvSome(p, len);
        if (n <= 0)
            return false;
        p += n;
        len -= n;
    }
    return true;
}

static bool rcPrintf(const char *fmt, ...)
{
    // every caller's output fits rcOut: the longest is a LIST line with an 800-byte name
    va_list args;
    va_start(args, fmt);
    int n = vsprintf(rcOut, fmt, args);
    va_end(args);
    return n >= 0 && rcSendAll(rcOut, (size_t)n);
}

static bool rcReadLine(void)
{
    size_t n = 0;
    while (n < sizeof(rcLine) - 1)
    {
        if (rcInPos >= rcInLen)
        {
            ssize_t got = rcRecvSome(rcIn, sizeof(rcIn));
            if (got <= 0)
                return false;
            rcInPos = 0;
            rcInLen = got;
            // rcRecvSome copied into rcIn itself: nothing to move
        }
        char c = (char)rcIn[rcInPos++];
        if (c == '\n')
        {
            rcLine[n] = 0;
            return true;
        }
        if (c != '\r')
            rcLine[n++] = c;
    }
    return false;   // line too long: protocol error
}

// ---------------------------------------------------------------- SD card helpers

// UTF-8 path -> UTF-16 FS_Path in buffer `which`. Absolute paths only, no "..".
static bool rcPath(const char *path, int which, FS_Path *out, ssize_t *outUnits)
{
    if (path[0] != '/' || strstr(path, "..") != NULL)
        return false;
    ssize_t units = utf8_to_utf16(rcPath16[which], (const u8 *)path, 510);
    if (units <= 0 || units >= 510)
        return false;
    rcPath16[which][units] = 0;
    *out = (FS_Path){ PATH_UTF16, (units + 1) * 2, rcPath16[which] };
    if (outUnits)
        *outUnits = units;
    return true;
}

static u64 rcMtime(const FS_Path *p)
{
    u64 t = 0;
    if (R_FAILED(FSUSER_ControlArchive(rcArch, ARCHIVE_ACTION_GET_TIMESTAMP, (void *)p->data, p->size, &t, sizeof(t))))
        return 0;
    return t / 1000 + 946684800ULL;   // ms since 2000 -> UNIX seconds
}

static void rcMkdirs(const char *path)
{
    char part[512];
    size_t len = strlen(path);
    if (len >= sizeof(part))
        return;
    for (size_t i = 1; i <= len; i++)
    {
        if (path[i] == '/' || path[i] == 0)
        {
            FS_Path fp;
            memcpy(part, path, i);
            part[i] = 0;
            if (rcPath(part, 0, &fp, NULL))
                FSUSER_CreateDirectory(rcArch, fp, 0);   // already there is fine
        }
    }
}

static bool cmdList(const char *path)
{
    FS_Path fp;
    ssize_t units;
    Handle dir;
    if (!rcPath(path, 0, &fp, &units) || R_FAILED(FSUSER_OpenDirectory(&dir, rcArch, fp)))
        return rcPrintf("OK\n.\n");
    if (!rcPrintf("OK\n"))
    {
        FSDIR_Close(dir);
        return false;
    }

    // rcPath16[1] = "<dir>/" so each entry's full path can be built for its timestamp
    memcpy(rcPath16[1], rcPath16[0], units * 2);
    if (units > 1)
        rcPath16[1][units++] = '/';

    bool ok = true;
    u32 count = 0;
    while (ok && R_SUCCEEDED(FSDIR_Read(dir, &count, 1, &rcEntry)) && count == 1)
    {
        char name[800];
        ssize_t n = utf16_to_utf8((u8 *)name, rcEntry.name, sizeof(name) - 1);
        if (n <= 0)
            continue;
        name[n] = 0;

        size_t nameUnits = 0;
        while (nameUnits < 0x105 && rcEntry.name[nameUnits] != 0)
            nameUnits++;
        u64 mtime = 0;
        if ((size_t)units + nameUnits < 510)
        {
            memcpy(rcPath16[1] + units, rcEntry.name, nameUnits * 2);
            rcPath16[1][units + nameUnits] = 0;
            FS_Path entryPath = { PATH_UTF16, (units + nameUnits + 1) * 2, rcPath16[1] };
            mtime = rcMtime(&entryPath);
        }
        bool isDir = (rcEntry.attributes & FS_ATTRIBUTE_DIRECTORY) != 0;
        ok = rcPrintf("%c\t%llu\t%llu\t%s\n", isDir ? 'd' : 'f', isDir ? 0ULL : rcEntry.fileSize, mtime, name);
    }
    FSDIR_Close(dir);
    return ok && rcPrintf(".\n");
}

static bool cmdStat(const char *path)
{
    FS_Path fp;
    Handle h;
    if (!rcPath(path, 0, &fp, NULL))
        return rcPrintf("NONE\n");
    if (R_SUCCEEDED(FSUSER_OpenFile(&h, rcArch, fp, FS_OPEN_READ, 0)))
    {
        u64 size = 0;
        FSFILE_GetSize(h, &size);
        FSFILE_Close(h);
        return rcPrintf("OK f %llu %llu\n", size, rcMtime(&fp));
    }
    if (R_SUCCEEDED(FSUSER_OpenDirectory(&h, rcArch, fp)))
    {
        FSDIR_Close(h);
        return rcPrintf("OK d 0 0\n");
    }
    return rcPrintf("NONE\n");
}

static bool cmdGet(const char *path)
{
    FS_Path fp;
    Handle h;
    u64 size = 0;
    if (!rcPath(path, 0, &fp, NULL) || R_FAILED(FSUSER_OpenFile(&h, rcArch, fp, FS_OPEN_READ, 0)))
        return rcPrintf("ERR missing\n");
    FSFILE_GetSize(h, &size);
    bool ok = rcPrintf("OK %llu\n", size);
    for (u64 off = 0; ok && off < size;)
    {
        u32 got = 0;
        u32 want = size - off > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(size - off);
        if (R_FAILED(FSFILE_Read(h, &got, off, rcBuf, want)) || got == 0)
        {
            ok = false;   // the hub sees a short read and discards it
            break;
        }
        ok = rcSendAll(rcBuf, got);
        off += got;
    }
    FSFILE_Close(h);
    return ok;
}

static bool cmdRead(char *args)
{
    // "<offset> <length> <path>": the path comes last because it may contain spaces
    char *sp1 = strchr(args, ' ');
    char *sp2 = sp1 ? strchr(sp1 + 1, ' ') : NULL;
    if (sp2 == NULL)
        return rcPrintf("ERR\n");
    *sp1 = 0;
    *sp2 = 0;
    bool ok1 = false, ok2 = false;
    u64 off = xstrtoull(args, NULL, 10, false, &ok1);
    u32 len = xstrtoul(sp1 + 1, NULL, 10, false, &ok2);
    FS_Path fp;
    Handle h;
    if (!ok1 || !ok2 || len > sizeof(rcBuf) || !rcPath(sp2 + 1, 0, &fp, NULL) || R_FAILED(FSUSER_OpenFile(&h, rcArch, fp, FS_OPEN_READ, 0)))
        return rcPrintf("ERR\n");
    u32 got = 0;
    Result res = FSFILE_Read(h, &got, off, rcBuf, len);
    FSFILE_Close(h);
    if (R_FAILED(res))
        return rcPrintf("ERR\n");
    return rcPrintf("OK %lu\n", got) && rcSendAll(rcBuf, got);
}

static bool cmdPut(char *args)
{
    // "<path> <size>": the size is after the last space, the path may contain spaces
    char *sp = strrchr(args, ' ');
    if (sp == NULL)
        return false;
    *sp = 0;
    bool okSize = false;
    u64 size = xstrtoull(sp + 1, NULL, 10, false, &okSize);
    if (!okSize)
        return false;
    const char *path = args;

    char tmp[560];
    FS_Path target, temp;
    if (strlen(path) > 500 || !rcPath(path, 0, &target, NULL))
        return false;   // can't skip the data cleanly: end the session
    sprintf(tmp, "%s.rctmp", path);
    if (!rcPath(tmp, 1, &temp, NULL))
        return false;

    Handle h;
    FSUSER_DeleteFile(rcArch, temp);
    if (R_FAILED(FSUSER_CreateFile(rcArch, temp, 0, size)) || R_FAILED(FSUSER_OpenFile(&h, rcArch, temp, FS_OPEN_WRITE, 0)))
        return false;
    bool ok = true;
    for (u64 off = 0; ok && off < size;)
    {
        u32 want = size - off > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(size - off);
        u32 wrote = 0;
        ok = rcRecvAll(rcBuf, want) && R_SUCCEEDED(FSFILE_Write(h, &wrote, off, rcBuf, want, 0)) && wrote == want;
        off += want;
    }
    if (ok)
        ok = R_SUCCEEDED(FSFILE_Flush(h));
    FSFILE_Close(h);
    if (!ok)
    {
        FSUSER_DeleteFile(rcArch, temp);
        return false;
    }
    // The old file is moved aside (not deleted) before the new one takes its name, and only removed once the new one is
    // in, so the SD card is never left without the save. If the new one won't go in, the old one is put back and the
    // new one kept as .rctmp (the next PUT of this file starts by removing it). `tmp` and path buffer 1 are reused for
    // the .rcold name: Rosalina's memory is tight.
    FS_Path old;
    sprintf(tmp, "%s.rcold", path);
    if (!rcPath(tmp, 1, &old, NULL))
        return rcPrintf("ERR rename\n");
    FSUSER_DeleteFile(rcArch, old);   // left by a PUT cut short earlier
    bool hadOld = R_SUCCEEDED(FSUSER_RenameFile(rcArch, target, rcArch, old));   // fails when there's no file yet
    sprintf(tmp, "%s.rctmp", path);
    if (!rcPath(tmp, 1, &temp, NULL) || R_FAILED(FSUSER_RenameFile(rcArch, temp, rcArch, target)))
    {
        sprintf(tmp, "%s.rcold", path);
        if (hadOld && rcPath(tmp, 1, &old, NULL))
            FSUSER_RenameFile(rcArch, old, rcArch, target);
        return rcPrintf("ERR rename\n");
    }
    if (hadOld)
    {
        sprintf(tmp, "%s.rcold", path);
        if (rcPath(tmp, 1, &old, NULL))
            FSUSER_DeleteFile(rcArch, old);
    }
    return rcPrintf("OK\n");
}

static bool cmdNote(char *args)
{
    // "<title>\t<text>" -> a HOME Menu notification
    char *tab = strchr(args, '\t');
    const char *text = "";
    if (tab != NULL)
    {
        *tab = 0;
        text = tab + 1;
    }
    static u16 title16[33], text16[256];
    ssize_t t = utf8_to_utf16(title16, (const u8 *)args, 32);
    ssize_t m = utf8_to_utf16(text16, (const u8 *)text, 255);
    if (t >= 0 && m >= 0 && R_SUCCEEDED(newsInit()))
    {
        title16[t] = 0;
        text16[m] = 0;
        NEWS_AddNotification(title16, t, text16, m, NULL, 0, false);
        newsExit();
    }
    return rcPrintf("OK\n");
}

// ---------------------------------------------------------------- installed games (AM) and their icons

static const FS_MediaType rcMedia[] = { MEDIATYPE_SD, MEDIATYPE_GAME_CARD, MEDIATYPE_NAND };
static const char *rcMediaName[] = { "sd", "card", "nand" };
static u64 rcTitleIds[256];

static bool cmdTitles(void)
{
    Result res = amInit();
    if (R_FAILED(res))
        return rcPrintf("ERR am %08lx\n", res);
    bool ok = rcPrintf("OK\n");
    // a DS cartridge isn't a 3DS title, so AM can't list it: its header names it ("#dscard <game code> <title>")
    bool inserted = false;
    FS_CardType cardType = CARD_CTR;
    if (R_SUCCEEDED(FSUSER_CardSlotIsInserted(&inserted)) && inserted && R_SUCCEEDED(FSUSER_GetCardType(&cardType)) && cardType == CARD_TWL)
    {
        u8 *hdr = (u8 *)rcTitleIds;   // reused before the title list is read: 2 KB, the header is 0x3B4 bytes
        char code[5], title[13];
        if (R_SUCCEEDED(FSUSER_GetLegacyRomHeader(MEDIATYPE_GAME_CARD, 0, hdr)))
        {
            for (int k = 0; k < 4; k++)
                code[k] = (hdr[0x0C + k] > 0x20 && hdr[0x0C + k] < 0x7F) ? hdr[0x0C + k] : '_';
            for (int k = 0; k < 12; k++)
                title[k] = (hdr[k] >= 0x20 && hdr[k] < 0x7F) ? hdr[k] : ' ';
            code[4] = 0;
            title[12] = 0;
            ok = rcPrintf("#dscard %s %s\n", code, title);
        }
        else
            ok = rcPrintf("#dscard ____\n");
    }
    for (int m = 0; ok && m < 3; m++)
    {
        u32 count = 0, got = 0;
        res = AM_GetTitleCount(rcMedia[m], &count);
        if (R_FAILED(res))
        {
            ok = rcPrintf("#count %s %08lx\n", rcMediaName[m], res);   // '#' lines are notes for the log
            continue;
        }
        if (count == 0)
            continue;
        if (count > sizeof(rcTitleIds) / sizeof(rcTitleIds[0]))
            count = sizeof(rcTitleIds) / sizeof(rcTitleIds[0]);
        res = AM_GetTitleList(&got, rcMedia[m], count, rcTitleIds);
        if (R_FAILED(res))
        {
            ok = rcPrintf("#list %s %08lx\n", rcMediaName[m], res);
            continue;
        }
        for (u32 i = 0; ok && i < got; i++)
        {
            u32 high = (u32)(rcTitleIds[i] >> 32);
            if (high != 0x00040000 && high != 0x00048004)
                continue;   // only games and DSiWare
            AM_TitleInfo entry = {0};
            AM_GetTitleInfo(rcMedia[m], 1, &rcTitleIds[i], &entry);
            ok = rcPrintf("%016llx\t%s\t%llu\n", rcTitleIds[i], rcMediaName[m], entry.size);
        }
    }
    amExit();
    return ok && rcPrintf(".\n");
}

// "UPDATES": installed game updates and DLC on the SD card, with their versions (protocol 13), so the hub can tell
// when the 3DS has a newer update than the NAS. -> OK, then "<title id>\t<version>\t<size>" lines, then "."
static bool cmdUpdates(void)
{
    Result res = amInit();
    if (R_FAILED(res))
        return rcPrintf("ERR am %08lx\n", res);
    u32 count = 0, got = 0;
    bool ok = rcPrintf("OK\n");
    if (R_SUCCEEDED(res = AM_GetTitleCount(MEDIATYPE_SD, &count)) && count > 0)
    {
        if (count > sizeof(rcTitleIds) / sizeof(rcTitleIds[0]))
            count = sizeof(rcTitleIds) / sizeof(rcTitleIds[0]);
        res = AM_GetTitleList(&got, MEDIATYPE_SD, count, rcTitleIds);
    }
    if (R_FAILED(res))
        ok = rcPrintf("#updates %08lx\n", res);
    for (u32 i = 0; ok && R_SUCCEEDED(res) && i < got; i++)
    {
        u32 high = (u32)(rcTitleIds[i] >> 32);
        if (high != 0x0004000E && high != 0x0004008C)
            continue;   // updates and DLC only
        AM_TitleInfo entry = {0};
        AM_GetTitleInfo(MEDIATYPE_SD, 1, &rcTitleIds[i], &entry);
        ok = rcPrintf("%016llx\t%u\t%llu\n", rcTitleIds[i], (unsigned)entry.version, entry.size);
    }
    amExit();
    return ok && rcPrintf(".\n");
}

static bool cmdSmdh(char *arg)
{
    // "<title id hex> <sd|card|nand>": the title's SMDH (name, publisher, icons), read like FBI does
    char *sp = strchr(arg, ' ');
    if (sp == NULL)
        return rcPrintf("ERR\n");
    *sp = 0;
    bool okId = false;
    u64 tid = xstrtoull(arg, NULL, 16, false, &okId);
    int m = 0;
    while (m < 3 && strcmp(sp + 1, rcMediaName[m]) != 0)
        m++;
    if (!okId || m == 3)
        return rcPrintf("ERR\n");

    u32 lowPath[4] = { (u32)tid, (u32)(tid >> 32), rcMedia[m], 0 };
    static const u32 filePath[5] = { 0, 0, 2, 0x6E6F6369, 0 };   // "icon"
    FS_Path archivePath = { PATH_BINARY, sizeof(lowPath), lowPath };
    FS_Path path = { PATH_BINARY, sizeof(filePath), filePath };
    Handle h;
    if (R_FAILED(FSUSER_OpenFileDirectly(&h, ARCHIVE_SAVEDATA_AND_CONTENT, archivePath, path, FS_OPEN_READ, 0)))
        return rcPrintf("ERR\n");
    u64 size = 0;
    FSFILE_GetSize(h, &size);
    if (size > 0x36C0)
        size = 0x36C0;
    bool ok = size > 0 && rcPrintf("OK %llu\n", size);
    bool readable = true;
    for (u64 off = 0; ok && off < size;)
    {
        u32 got = 0, want = size - off > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(size - off);
        // a read that fails part way: the rest goes as zeros, so the check-in carries on (the hub already has the
        // size; it keeps the name if that came through, and asks again another time). Ending the session here cut
        // off every check-in that asked for this title's icon ("Mini PC not reachable" until it gave up).
        if (readable && (R_FAILED(FSFILE_Read(h, &got, off, rcBuf, want)) || got == 0))
            readable = false;
        if (!readable)
        {
            memset(rcBuf, 0, want);
            got = want;
        }
        ok = rcSendAll(rcBuf, got);
        off += got;
    }
    FSFILE_Close(h);
    return size > 0 ? ok : rcPrintf("ERR\n");
}

static bool rcDrain(u64 left)
{
    // read and discard bytes the hub already sent, so a refused install doesn't end the whole check-in
    while (left > 0)
    {
        u32 want = left > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)left;
        if (!rcRecvAll(rcBuf, want))
            return false;
        left -= want;
    }
    return true;
}

static bool cmdInstall(char *arg)
{
    // "<size>" then the CIA's bytes: streamed straight into AM, like FBI's network install.
    // Any failure is answered with "ERR <stage> <result>" (after the rest of the bytes are read).
    // "<size> [nand]": DS-mode titles (TWL, 00048xxx) live in system memory; AM refuses them on the SD card
    bool nand = strstr(arg, " nand") != NULL;
    bool okSize = false;
    u64 size = xstrtoull(arg, NULL, 10, false, &okSize);
    if (!okSize || size == 0)
        return false;
    Result res = amInit();
    if (R_FAILED(res))
        return rcDrain(size) && rcPrintf("ERR am %08lx\n", res);
    Handle cia = 0;
    res = AM_StartCiaInstall(nand ? MEDIATYPE_NAND : MEDIATYPE_SD, &cia);
    if (R_FAILED(res))
    {
        amExit();
        return rcDrain(size) && rcPrintf("ERR start %08lx\n", res);
    }
    u64 off = 0;
    for (; off < size;)
    {
        u32 want = size - off > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(size - off);
        u32 wrote = 0;
        if (!rcRecvAll(rcBuf, want))
        {
            AM_CancelCIAInstall(cia);
            amExit();
            return false;
        }
        res = FSFILE_Write(cia, &wrote, off, rcBuf, want, 0);
        off += want;
        if (R_FAILED(res) || wrote != want)
        {
            AM_CancelCIAInstall(cia);
            amExit();
            return rcDrain(size - off) && rcPrintf("ERR write %08lx\n", res);
        }
    }
    res = AM_FinishCiaInstall(cia);
    amExit();
    return R_SUCCEEDED(res) ? rcPrintf("OK\n") : rcPrintf("ERR finish %08lx\n", res);
}

// RMDIR <path>: a folder and everything in it (protocol 17), for removing a game's own data folder (/3ds/sims).
// The SD card's root and the folders the system, Luma, Retro Cloud and the homebrew launcher need are refused.
static bool cmdRmdir(char *arg)
{
    char low[128];
    size_t n = strlen(arg);
    while (n > 1 && arg[n - 1] == '/')
        arg[--n] = 0;
    if (arg[0] != '/' || n < 2 || n >= sizeof(low) || strstr(arg, "..") != NULL)
        return rcPrintf("ERR path\n");
    for (size_t i = 0; i <= n; i++)
        low[i] = (arg[i] >= 'A' && arg[i] <= 'Z') ? arg[i] + 32 : arg[i];
    static const char *const exact[] = { "/3ds", "/dcim", "/private", "/roms", "/gm9", "/_nds", NULL };
    static const char *const under[] = { "/nintendo 3ds", "/luma", "/retrocloud", NULL };
    for (int i = 0; exact[i]; i++)
        if (strcmp(low, exact[i]) == 0)
            return rcPrintf("ERR protected\n");
    for (int i = 0; under[i]; i++)
    {
        size_t k = strlen(under[i]);
        if (strncmp(low, under[i], k) == 0 && (low[k] == 0 || low[k] == '/'))
            return rcPrintf("ERR protected\n");
    }
    FS_Path fp;
    if (!rcPath(arg, 0, &fp, NULL))
        return rcPrintf("ERR path\n");
    Result res = FSUSER_DeleteDirectoryRecursively(rcArch, fp);
    return R_SUCCEEDED(res) ? rcPrintf("OK\n") : rcPrintf("ERR %08lx\n", res);
}

static bool cmdUninstall(char *arg)
{
    bool okId = false;
    u64 tid = xstrtoull(arg, NULL, 16, false, &okId);
    if (!okId || (tid >> 32) != 0x00040000)
        return rcPrintf("ERR\n");
    Result res = amInit();
    if (R_FAILED(res))
        return rcPrintf("ERR am %08lx\n", res);
    res = AM_DeleteTitle(MEDIATYPE_SD, tid);
    amExit();
    return R_SUCCEEDED(res) ? rcPrintf("OK\n") : rcPrintf("ERR %08lx\n", res);
}

// ---------------------------------------------------------------- 3DS game saves (like Checkpoint)

static u64 rcRunningTid;
static FS_DirectoryEntry rcSaveEntry;

static int rcMediaIndex(const char *name)
{
    for (int m = 0; m < 3; m++)
        if (strcmp(name, rcMediaName[m]) == 0)
            return m;
    return -1;
}

// "<tid> <media> rest...": opens the title's save archive. *rest points after the media word.
static Result rcOpenSave(char *args, FS_Archive *out, char **rest, u64 *outTid)
{
    char *sp1 = strchr(args, ' ');
    if (sp1 == NULL)
        return -1;
    *sp1 = 0;
    char *media = sp1 + 1;
    char *sp2 = strchr(media, ' ');
    if (sp2 != NULL)
        *sp2 = 0;
    *rest = sp2 ? sp2 + 1 : media + strlen(media);
    bool ok = false;
    u64 tid = xstrtoull(args, NULL, 16, false, &ok);
    int m = rcMediaIndex(media);
    if (!ok || m < 0)
        return -1;
    if (tid == rcRunningTid)
        return -2;
    *outTid = tid;
    u32 lowPath[3] = { rcMedia[m], (u32)tid, (u32)(tid >> 32) };
    FS_Path ap = { PATH_BINARY, sizeof(lowPath), lowPath };
    return FSUSER_OpenArchive(out, ARCHIVE_USER_SAVEDATA, ap);
}

static bool rcSaveErr(Result res)
{
    return res == -2 ? rcPrintf("ERR running\n") : rcPrintf("ERR %08lx\n", res);
}

static bool rcSaveListDir(FS_Archive arch, char *path, int depth)
{
    FS_Path fp;
    Handle dir;
    if (!rcPath(path, 1, &fp, NULL) || R_FAILED(FSUSER_OpenDirectory(&dir, arch, fp)))
        return true;
    bool ok = true;
    u32 count = 0;
    size_t len = strlen(path);
    while (ok && R_SUCCEEDED(FSDIR_Read(dir, &count, 1, &rcSaveEntry)) && count == 1)
    {
        char name[160];
        ssize_t n = utf16_to_utf8((u8 *)name, rcSaveEntry.name, sizeof(name) - 1);
        if (n <= 0 || len + n + 2 >= 300)
            continue;
        name[n] = 0;
        bool isDir = (rcSaveEntry.attributes & FS_ATTRIBUTE_DIRECTORY) != 0;
        char child[320];
        sprintf(child, "%s%s%s", path, len > 1 ? "/" : "", name);
        ok = rcPrintf("%c\t%llu\t%s\n", isDir ? 'd' : 'f', isDir ? 0ULL : rcSaveEntry.fileSize, child);
        if (ok && isDir && depth < 3)
        {
            FSDIR_Close(dir);   // recursion reuses the entry buffer: reopen this level afterwards
            ok = rcSaveListDir(arch, child, depth + 1);
            if (!rcPath(path, 1, &fp, NULL) || R_FAILED(FSUSER_OpenDirectory(&dir, arch, fp)))
                return ok;
            // skip the entries already listed
            bool seen = false;
            while (!seen && R_SUCCEEDED(FSDIR_Read(dir, &count, 1, &rcSaveEntry)) && count == 1)
            {
                char again[160];
                ssize_t m2 = utf16_to_utf8((u8 *)again, rcSaveEntry.name, sizeof(again) - 1);
                if (m2 > 0)
                {
                    again[m2] = 0;
                    seen = strcmp(again, name) == 0;
                }
            }
        }
    }
    FSDIR_Close(dir);
    return ok;
}

static bool cmdSaveList(char *args)
{
    FS_Archive arch;
    char *rest;
    u64 tid;
    Result res = rcOpenSave(args, &arch, &rest, &tid);
    if (R_FAILED(res))
        return rcSaveErr(res);
    char root[512] = "/";
    bool ok = rcPrintf("OK\n") && rcSaveListDir(arch, root, 0) && rcPrintf(".\n");
    FSUSER_CloseArchive(arch);
    return ok;
}

static bool cmdSaveGet(char *args)
{
    FS_Archive arch;
    char *path;
    u64 tid;
    Result res = rcOpenSave(args, &arch, &path, &tid);
    if (R_FAILED(res))
        return rcSaveErr(res);
    FS_Path fp;
    Handle h = 0;
    bool ok;
    if (!rcPath(path, 1, &fp, NULL) || R_FAILED(res = FSUSER_OpenFile(&h, arch, fp, FS_OPEN_READ, 0)))
        ok = rcPrintf("ERR %08lx\n", res);
    else
    {
        u64 size = 0;
        FSFILE_GetSize(h, &size);
        ok = rcPrintf("OK %llu\n", size);
        for (u64 off = 0; ok && off < size;)
        {
            u32 got = 0, want = size - off > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(size - off);
            if (R_FAILED(FSFILE_Read(h, &got, off, rcBuf, want)) || got == 0)
            {
                ok = false;
                break;
            }
            ok = rcSendAll(rcBuf, got);
            off += got;
        }
        FSFILE_Close(h);
    }
    FSUSER_CloseArchive(arch);
    return ok;
}

static bool cmdSavePut(char *args)
{
    // "<tid> <media> <size> <path>" + bytes
    FS_Archive arch;
    char *rest;
    u64 tid;
    Result res = rcOpenSave(args, &arch, &rest, &tid);
    char *sp = strchr(rest, ' ');
    bool okSize = false;
    u64 size = 0;
    if (sp != NULL)
    {
        *sp = 0;
        size = xstrtoull(rest, NULL, 10, false, &okSize);
    }
    if (R_FAILED(res) || !okSize || size > 0x1000000)
    {
        if (R_SUCCEEDED(res))
            FSUSER_CloseArchive(arch);
        return false;   // the bytes can't be skipped cleanly: end the session
    }
    char *path = sp + 1;
    FS_Path fp;
    Handle h = 0;
    bool ok = rcPath(path, 1, &fp, NULL);
    if (ok)   // parent folders first
    {
        char part[512];
        for (size_t i = 1; path[i] && i < sizeof(part); i++)
            if (path[i] == '/')
            {
                FS_Path dp;
                memcpy(part, path, i);
                part[i] = 0;
                if (rcPath(part, 0, &dp, NULL))
                    FSUSER_CreateDirectory(arch, dp, 0);
            }
        rcPath(path, 1, &fp, NULL);
        FSUSER_DeleteFile(arch, fp);
        res = FSUSER_CreateFile(arch, fp, 0, size);
        ok = R_SUCCEEDED(res) && R_SUCCEEDED(res = FSUSER_OpenFile(&h, arch, fp, FS_OPEN_WRITE, 0));
    }
    bool stream = true;
    for (u64 off = 0; off < size;)
    {
        u32 want = size - off > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(size - off), wrote = 0;
        if (!rcRecvAll(rcBuf, want))
        {
            stream = false;
            break;
        }
        if (ok)
        {
            res = FSFILE_Write(h, &wrote, off, rcBuf, want, 0);
            ok = R_SUCCEEDED(res) && wrote == want;
        }
        off += want;
    }
    if (h)
        FSFILE_Close(h);
    if (ok && stream)
        res = FSUSER_ControlArchive(arch, ARCHIVE_ACTION_COMMIT_SAVE_DATA, NULL, 0, NULL, 0);
    FSUSER_CloseArchive(arch);
    if (!stream)
        return false;
    return ok && R_SUCCEEDED(res) ? rcPrintf("OK\n") : rcPrintf("ERR %08lx\n", res);
}

static bool cmdSaveInfo(char *args)
{
    char *sp = strchr(args, ' ');
    if (sp == NULL)
        return rcPrintf("ERR\n");
    *sp = 0;
    bool ok = false;
    u64 tid = xstrtoull(args, NULL, 16, false, &ok);
    int m = rcMediaIndex(sp + 1);
    if (!ok || m < 0)
        return rcPrintf("ERR\n");
    u32 lowPath[3] = { rcMedia[m], (u32)tid, (u32)(tid >> 32) };
    FS_Path ap = { PATH_BINARY, sizeof(lowPath), lowPath };
    u32 total = 0, dirs = 0, files = 0;
    bool dup = false;
    Result res = FSUSER_GetFormatInfo(&total, &dirs, &files, &dup, ARCHIVE_USER_SAVEDATA, ap);
    return R_SUCCEEDED(res) ? rcPrintf("OK %lu %lu %lu %d\n", total, dirs, files, dup ? 1 : 0) : rcPrintf("ERR %08lx\n", res);
}

// ---------------------------------------------------------------- GBA Virtual Console saves (protocol 12)
// A GBA VC title's save is one file only FS's PXI service exposes: AGB_FIRM's save container (two slots of a 0x200
// header and the save). The hub reads it, and writes a new save into a slot; the slot's CMAC is then made by FS for
// this console and title from the SHA-256 the hub sends (as Checkpoint does), or AGB_FIRM would refuse the save.

static Handle rcPxi;
static const u32 rcVcFilePath[5] = { 1, 1, 3, 0, 0 };

static Result rcVcOpen(char *args, FSPXI_Archive *arch, FSPXI_File *file, char **rest, u32 flags)
{
    char *sp1 = strchr(args, ' ');
    if (sp1 == NULL)
        return -1;
    *sp1 = 0;
    char *media = sp1 + 1;
    char *sp2 = strchr(media, ' ');
    if (sp2 != NULL)
        *sp2 = 0;
    *rest = sp2 ? sp2 + 1 : media + strlen(media);
    bool ok = false;
    u64 tid = xstrtoull(args, NULL, 16, false, &ok);
    int m = rcMediaIndex(media);
    if (!ok || m < 0)
        return -1;
    Result res = 0;
    if (rcPxi == 0 && R_FAILED(res = svcControlService(SERVICEOP_STEAL_CLIENT_SESSION, &rcPxi, "PxiFS0")))
    {
        rcPxi = 0;
        return res;
    }
    const u32 ap[4] = { (u32)tid, (u32)(tid >> 32), rcMedia[m], 1 };
    if (R_FAILED(res = FSPXI_OpenArchive(rcPxi, arch, ARCHIVE_SAVEDATA_AND_CONTENT, (FS_Path){ PATH_BINARY, sizeof(ap), ap })))
        return res;
    if (R_FAILED(res = FSPXI_OpenFile(rcPxi, file, *arch, (FS_Path){ PATH_BINARY, sizeof(rcVcFilePath), rcVcFilePath }, flags, 0)))
        FSPXI_CloseArchive(rcPxi, *arch);
    return res;
}

static void rcVcClose(FSPXI_Archive arch, FSPXI_File file)
{
    FSPXI_CloseFile(rcPxi, file);
    FSPXI_CloseArchive(rcPxi, arch);
}

// "VCREAD <tid> <media> <offset> <length>": length 0 just gives the container's size. -> "OK <size> <length>\n" + bytes
static bool cmdVcRead(char *args)
{
    FSPXI_Archive arch;
    FSPXI_File file;
    char *rest;
    Result res = rcVcOpen(args, &arch, &file, &rest, FS_OPEN_READ);
    if (R_FAILED(res))
        return rcPrintf("ERR %08lx\n", res);
    char *sp = strchr(rest, ' ');
    bool ok1 = false, ok2 = false;
    u64 off = 0, len = 0, size = 0;
    if (sp != NULL)
    {
        *sp = 0;
        off = xstrtoull(rest, NULL, 10, false, &ok1);
        len = xstrtoull(sp + 1, NULL, 10, false, &ok2);
    }
    FSPXI_GetFileSize(rcPxi, file, &size);
    if (!ok1 || !ok2 || off > size)
    {
        rcVcClose(arch, file);
        return rcPrintf("ERR args\n");
    }
    if (len > size - off)
        len = size - off;
    bool ok = rcPrintf("OK %llu %llu\n", size, len);
    for (u64 done = 0; ok && done < len;)
    {
        u32 got = 0, want = len - done > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(len - done);
        if (R_FAILED(FSPXI_ReadFile(rcPxi, file, &got, off + done, rcBuf, want)) || got != want)
        {
            ok = false;   // mid-transfer: the hub sees the connection end and tries again next time
            break;
        }
        ok = rcSendAll(rcBuf, got);
        done += got;
    }
    rcVcClose(arch, file);
    return ok;
}

static int rcHexNibble(char c)
{
    return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
}

// "VCWRITE <tid> <media> <offset> <length> <cmac offset> <sha256 hex>" + bytes: the save into its slot, then the slot's
// CMAC over the hub's SHA-256 (of header 0x30..0x200 + the new save)
static bool cmdVcWrite(char *args)
{
    FSPXI_Archive arch;
    FSPXI_File file;
    char *rest;
    Result res = rcVcOpen(args, &arch, &file, &rest, FS_OPEN_READ | FS_OPEN_WRITE);
    char *f[4] = { rest, NULL, NULL, NULL };
    for (int i = 1; i < 4 && f[i - 1]; i++)
    {
        char *sp = strchr(f[i - 1], ' ');
        if (sp)
        {
            *sp = 0;
            f[i] = sp + 1;
        }
    }
    bool okOff = false, okLen = false, okCmac = false;
    u64 off = f[0] ? xstrtoull(f[0], NULL, 10, false, &okOff) : 0;
    u64 len = f[1] ? xstrtoull(f[1], NULL, 10, false, &okLen) : 0;
    u64 cmacOff = f[2] ? xstrtoull(f[2], NULL, 10, false, &okCmac) : 0;
    u8 hash[32];
    bool okHash = f[3] != NULL && strlen(f[3]) >= 64;
    for (int i = 0; okHash && i < 32; i++)
    {
        int hi = rcHexNibble(f[3][i * 2]), lo = rcHexNibble(f[3][i * 2 + 1]);
        okHash = hi >= 0 && lo >= 0;
        hash[i] = (u8)(hi << 4 | lo);
    }
    if (!okLen || len > 0x20000)
    {
        if (R_SUCCEEDED(res))
            rcVcClose(arch, file);
        return false;   // the bytes can't be skipped cleanly: end the session
    }
    bool ok = R_SUCCEEDED(res) && okOff && okCmac && okHash, stream = true;
    for (u64 done = 0; done < len;)
    {
        u32 want = len - done > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(len - done), wrote = 0;
        if (!rcRecvAll(rcBuf, want))
        {
            stream = false;
            break;
        }
        if (ok)
        {
            res = FSPXI_WriteFile(rcPxi, file, &wrote, off + done, rcBuf, want, FS_WRITE_FLUSH);
            ok = R_SUCCEEDED(res) && wrote == want;
        }
        done += want;
    }
    if (ok && stream)
    {
        // the first answer after opening the file can be stale: ask until two agree (as Checkpoint and PKSM do)
        u8 mac[16] = { 0 }, prev[16];
        for (int tries = 0; tries < 10; tries++)
        {
            memcpy(prev, mac, sizeof(mac));
            if (R_FAILED(res = FSPXI_CalcSavegameMAC(rcPxi, file, hash, sizeof(hash), mac, sizeof(mac))))
                break;
            if (tries > 0 && memcmp(prev, mac, sizeof(mac)) == 0)
                break;
        }
        u32 wrote = 0;
        ok = R_SUCCEEDED(res) && R_SUCCEEDED(res = FSPXI_WriteFile(rcPxi, file, &wrote, cmacOff, mac, sizeof(mac), FS_WRITE_FLUSH)) && wrote == sizeof(mac);
    }
    if (R_SUCCEEDED(res) || okLen)
        rcVcClose(arch, file);
    if (!stream)
        return false;
    return ok ? rcPrintf("OK\n") : rcPrintf("ERR %08lx\n", res);
}

// ---------------------------------------------------------------- DS cartridge saves (protocol 14)
// A DS game card keeps its save on a chip inside the card that FS doesn't expose. It answers on the card bus (SPI)
// through the pxi:dev service, the way TWLSaveTool and Checkpoint read it. This module only ever READS a cartridge;
// the hub decides what the save means. Chip types use TWLSaveTool's numbering, which the hub knows too:
// 0 EEPROM 512 B, 1 EEPROM 8 KB, 2 EEPROM 64 KB, 3 EEPROM 128 KB, 4-5 flash 256 KB, 6-7 flash 512 KB, 8 flash 1 MB,
// 9 flash 8 MB, 10 flash 512 KB infrared, 11 flash 256 KB infrared. Types 1 and 2 share one command format and 3
// another, so an EEPROM's size can't be told from its answers: the hub reads it as type 1 and tells by the data.
static bool rcPxiDevUp;
static volatile bool rcCartBusy;   // a write to the game card is under way: the console mustn't sleep until it's done
static u8 rcCartOld[0x400];        // what the chip holds, a kilobyte at a time, so only pages that differ are written

static Result rcSpiCmdData(int type, const void *cmd, u32 cmdSize, void *answer, u32 answerSize, const void *data, u32 dataSize)
{
    if (!rcPxiDevUp)
    {
        Result res = pxiDevInit();
        if (R_FAILED(res))
            return res;
        rcPxiDevUp = true;
    }
    bool ir = type == 10 || type == 11;   // infrared cards want one extra byte first, slower
    u8 op4 = pxiDevMakeTransferOption(BAUDRATE_4MHZ, BUSMODE_1BIT), op1 = pxiDevMakeTransferOption(BAUDRATE_1MHZ, BUSMODE_1BIT);
    u64 wait = pxiDevMakeWaitOperation(WAIT_NONE, DEASSERT_NONE, 0);
    u64 hf = 0;
    PXIDEV_SPIBuffer header = { &hf, ir ? 1 : 0, ir ? op1 : op4, wait };
    PXIDEV_SPIBuffer c = { (void *)cmd, cmdSize, op4, wait };
    PXIDEV_SPIBuffer a = { answer, answerSize, op4, wait };
    PXIDEV_SPIBuffer d = { (void *)data, dataSize, op4, wait };
    PXIDEV_SPIBuffer none = { NULL, 0, op4, wait };
    PXIDEV_SPIBuffer footer = { &hf, 0, op4, wait };
    return PXIDEV_SPIMultiWriteRead(&header, &c, &a, &d, &none, &footer);
}

static Result rcSpiCmd(int type, const void *cmd, u32 cmdSize, void *answer, u32 answerSize)
{
    return rcSpiCmdData(type, cmd, cmdSize, answer, answerSize, NULL, 0);
}

static Result rcSpiWaitIdle(int type)   // until the chip reports it isn't busy (bounded: a chip that never answers)
{
    u8 cmd = 5, sr = 0;   // RDSR
    for (int i = 0; i < 2000; i++)
    {
        Result res = rcSpiCmd(type, &cmd, 1, &sr, 1);
        if (R_FAILED(res))
            return res;
        if (!(sr & 1))
            return 0;
    }
    return -2;
}

static Result rcSpiIdent(int type, u32 *jedec, u8 *sr)
{
    u8 cmd = 0x9F, id[3] = { 0 }, reg = 0;   // RDID, then RDSR
    Result res = rcSpiWaitIdle(type);
    if (R_FAILED(res) || R_FAILED(res = rcSpiCmd(type, &cmd, 1, id, 3)))
        return res;
    cmd = 5;
    if (R_FAILED(res = rcSpiCmd(type, &cmd, 1, &reg, 1)))
        return res;
    *jedec = ((u32)id[0] << 16) | ((u32)id[1] << 8) | id[2];
    *sr = reg;
    return 0;
}

static u32 rcSpiCapacity(int type)
{
    static const u8 bits[] = { 9, 13, 16, 17, 18, 18, 19, 19, 20, 23, 19, 19 };
    return type >= 0 && type <= 11 ? 1u << bits[type] : 0;
}

// One READ command at a position: the address bytes the chip type wants, then n bytes of answer.
static Result rcSpiRead(int type, u32 pos, u8 *out, u32 n)
{
    u8 cmd[4] = { 3, 0, 0, 0 };
    if (type == 0)   // 512 B EEPROM: two 256 B halves, each with its own read command
    {
        u32 done = 0;
        if (pos < 0x100)
        {
            u32 len = 0x100 - pos < n ? 0x100 - pos : n;
            cmd[1] = (u8)pos;
            Result res = rcSpiCmd(type, cmd, 2, out, len);
            if (R_FAILED(res))
                return res;
            done = len;
        }
        if (done < n)
        {
            cmd[0] = 11;
            cmd[1] = (u8)(pos + done);
            return rcSpiCmd(type, cmd, 2, out + done, n - done);
        }
        return 0;
    }
    if (type == 1 || type == 2)
    {
        cmd[1] = (u8)(pos >> 8);
        cmd[2] = (u8)pos;
        return rcSpiCmd(type, cmd, 3, out, n);
    }
    cmd[1] = (u8)(pos >> 16);
    cmd[2] = (u8)(pos >> 8);
    cmd[3] = (u8)pos;
    return rcSpiCmd(type, cmd, 4, out, n);
}

static bool rcCardIsTwl(void)
{
    bool in = false;
    FS_CardType t = CARD_CTR;
    return R_SUCCEEDED(FSUSER_CardSlotIsInserted(&in)) && in && R_SUCCEEDED(FSUSER_GetCardType(&t)) && t == CARD_TWL;
}

// ---- writing (protocol 15): one page at a time, each enabled, written and waited for, as TWLSaveTool restores a save
static u32 rcSpiPageSize(int type)
{
    static const u16 eeprom[] = { 16, 32, 128, 256 };
    return type < 0 || type > 11 || type == 9 ? 0 : type < 4 ? eeprom[type] : 256;   // the 8 MB chip can't be written
}

static Result rcSpiEnableWrite(int type)
{
    u8 cmd = 6, sr = 0;   // WREN, then wait until the chip reports only "write enabled"
    Result res = rcSpiCmd(type, &cmd, 1, NULL, 0);
    if (R_FAILED(res) || type == 0)   // the 512 B EEPROM never clears the other bits: TWLSaveTool skips the wait too
        return res;
    cmd = 5;
    for (int i = 0; i < 2000; i++)
    {
        if (R_FAILED(res = rcSpiCmd(type, &cmd, 1, &sr, 1)))
            return res;
        if (!(sr & ~2))
            return 0;
    }
    return -2;
}

// One page (or less) at a position: the write command the chip type wants, then the data.
static Result rcSpiWritePage(int type, u32 pos, const u8 *data, u32 n)
{
    u8 cmd[4] = { 0 };
    u32 cmdSize = 4;
    if (type == 0)
    {
        cmdSize = 2;
        cmd[0] = pos >= 0x100 ? 10 : 2;   // WRHI / WRLO
        cmd[1] = (u8)pos;
    }
    else if (type == 1 || type == 2)
    {
        cmdSize = 3;
        cmd[0] = 2;   // WRITE
        cmd[1] = (u8)(pos >> 8);
        cmd[2] = (u8)pos;
    }
    else
    {
        cmd[0] = type == 3 ? 2 : 10;   // EEPROM 128 KB: WRITE; flash: PW (page write: erases and programs the page)
        cmd[1] = (u8)(pos >> 16);
        cmd[2] = (u8)(pos >> 8);
        cmd[3] = (u8)pos;
    }
    Result res = rcSpiEnableWrite(type);
    if (R_FAILED(res) || R_FAILED(res = rcSpiCmdData(type, cmd, cmdSize, NULL, 0, data, n)))
        return res;
    return rcSpiWaitIdle(type);
}

// "DSWRITE <type> <SD path>": that file (the whole save, put on the SD card first so no network is needed mid-write)
// goes onto the game card's chip. Only pages that differ from what the chip holds are written (a save between two
// sessions changes few of them, and every written page is several trips over the card bus); the console is kept
// awake until it's done, and a "P <bytes looked at>" line goes out now and then so the hub knows it's alive.
//   -> "P <n>" lines, then "OK <pages written> <pages>" | "ERR <why>"
static bool cmdDsWrite(char *args)
{
    char *sp = strchr(args, ' ');
    bool ok1 = false;
    if (sp == NULL)
        return rcPrintf("ERR args\n");
    *sp = 0;
    int type = (int)xstrtoul(args, NULL, 10, false, &ok1);
    u32 cap = rcSpiCapacity(type), page = rcSpiPageSize(type);
    if (!ok1 || cap == 0 || page == 0)
        return rcPrintf("ERR args\n");
    if (!rcCardIsTwl())
        return rcPrintf("ERR nocard\n");
    FS_Path fp;
    Handle h;
    u64 size = 0;
    if (!rcPath(sp + 1, 0, &fp, NULL) || R_FAILED(FSUSER_OpenFile(&h, rcArch, fp, FS_OPEN_READ, 0)))
        return rcPrintf("ERR missing\n");
    FSFILE_GetSize(h, &size);
    if (size != cap)
    {
        FSFILE_Close(h);
        return rcPrintf("ERR size\n");
    }
    rcCartBusy = true;
    Result res = rcSpiWaitIdle(type);
    u32 written = 0, pages = 0;
    bool alive = true;   // progress lines stop going out once the hub has gone, but the write itself is finished regardless
    for (u64 off = 0; R_SUCCEEDED(res) && off < size;)
    {
        u32 got = 0;
        u32 want = size - off > sizeof(rcBuf) ? sizeof(rcBuf) : (u32)(size - off);
        if (R_FAILED(res = FSFILE_Read(h, &got, off, rcBuf, want)) || got != want)
        {
            res = R_FAILED(res) ? res : -3;
            break;
        }
        for (u32 k = 0; R_SUCCEEDED(res) && k < got; k += sizeof(rcCartOld))
        {
            u32 n = got - k > sizeof(rcCartOld) ? sizeof(rcCartOld) : got - k;
            if (R_FAILED(res = rcSpiRead(type, (u32)off + k, rcCartOld, n)))
                break;
            for (u32 p = 0; R_SUCCEEDED(res) && p < n; p += page)
            {
                u32 len = n - p > page ? page : n - p;
                pages++;
                if (memcmp(rcBuf + k + p, rcCartOld + p, len) == 0)
                    continue;
                res = rcSpiWritePage(type, (u32)off + k + p, rcBuf + k + p, len);
                written++;
            }
        }
        off += got;
        if (alive)
            alive = rcPrintf("P %llu\n", off);
    }
    rcCartBusy = false;
    FSFILE_Close(h);
    if (!alive)
        return false;
    return R_SUCCEEDED(res) ? rcPrintf("OK %lu %lu\n", written, pages) : rcPrintf("ERR %08lx\n", res);
}

// "DSCART": the DS game card in the slot and what its save chip says it is (nothing is written).
//   -> "OK <game code> <class> <type> <jedec hex> <status hex> <title>" | "NONE" | "ERR <why>"
//   class: eeprom512 | eeprom (type -1: 8, 64 or 128 KB, the hub tells by reading) | flash | none (an unknown chip)
static bool cmdDsCart(void)
{
    if (!rcCardIsTwl())
        return rcPrintf("NONE\n");
    u8 *hdr = (u8 *)rcTitleIds;   // reused as in TITLES: 2 KB, the header is 0x3B4 bytes
    if (R_FAILED(FSUSER_GetLegacyRomHeader(MEDIATYPE_GAME_CARD, 0, hdr)))
        return rcPrintf("ERR header\n");
    char code[5], title[13];
    for (int k = 0; k < 4; k++)
        code[k] = (hdr[0x0C + k] > 0x20 && hdr[0x0C + k] < 0x7F) ? hdr[0x0C + k] : '_';
    for (int k = 0; k < 12; k++)
        title[k] = (hdr[k] >= 0x20 && hdr[k] < 0x7F) ? hdr[k] : ' ';
    code[4] = 0;
    title[12] = 0;
    // Infrared cards (game codes starting with I) only answer with the extra byte; others are tried plainly first,
    // and as infrared when the answer makes no sense (TWLSaveTool's order).
    u32 jedec = 0;
    u8 sr = 0;
    int probe = code[0] == 'I' ? 9 : 4;
    Result res = rcSpiIdent(probe, &jedec, &sr);
    if (R_FAILED(res))
        return rcPrintf("ERR %08lx\n", res);
    bool plain = (sr & 0xFD) == 0x00, blankId = jedec == 0x00FFFFFF;
    if (probe == 4 && !(plain || ((sr & 0xFD) == 0xF0 && blankId)))
    {
        probe = 9;
        if (R_FAILED(res = rcSpiIdent(probe, &jedec, &sr)))
            return rcPrintf("ERR %08lx\n", res);
    }
    const char *cls = "none";
    int type = -1;
    if (probe == 9)
    {
        cls = "flash";
        type = jedec == 0x204012 || jedec == 0x621600 ? 11 : 10;
    }
    else if ((sr & 0xFD) == 0xF0 && blankId)
    {
        cls = "eeprom512";
        type = 0;
    }
    else if (plain && blankId)
        cls = "eeprom";
    else if (plain)
    {
        static const u32 ids[] = { 0x204012, 0x621600, 0x204013, 0x621100, 0x204014, 0x202017 };
        if (jedec == 0x204017)
            type = 9;
        for (int i = 0; type < 0 && i < 6; i++)
            if (jedec == ids[i])
                type = 4 + i;
        if (type >= 0)
            cls = "flash";
    }
    return rcPrintf("OK %s %s %d %06lx %02x %s\n", code, cls, type, jedec, sr, title);
}

// "DSREAD <type> <offset> <length>": that much of the game card's save, read as that chip type. -> "OK <length>\n" + bytes
static bool cmdDsRead(char *args)
{
    char *sp1 = strchr(args, ' ');
    char *sp2 = sp1 ? strchr(sp1 + 1, ' ') : NULL;
    bool ok1 = false, ok2 = false, ok3 = false;
    if (sp1 == NULL || sp2 == NULL)
        return rcPrintf("ERR args\n");
    *sp1 = 0;
    *sp2 = 0;
    int type = (int)xstrtoul(args, NULL, 10, false, &ok1);
    u32 off = xstrtoul(sp1 + 1, NULL, 10, false, &ok2);
    u32 len = xstrtoul(sp2 + 1, NULL, 10, false, &ok3);
    u32 cap = rcSpiCapacity(type);
    if (!ok1 || !ok2 || !ok3 || cap == 0 || off > cap)
        return rcPrintf("ERR args\n");
    if (!rcCardIsTwl())
        return rcPrintf("ERR nocard\n");
    if (len > cap - off)
        len = cap - off;
    Result res = rcSpiWaitIdle(type);
    if (R_FAILED(res))
        return rcPrintf("ERR %08lx\n", res);
    bool ok = rcPrintf("OK %lu\n", len);
    for (u32 done = 0; ok && done < len;)
    {
        u32 want = len - done > sizeof(rcBuf) ? sizeof(rcBuf) : len - done;
        if (R_FAILED(rcSpiRead(type, off + done, rcBuf, want)))
        {
            ok = false;   // mid-transfer: the hub sees the connection end and tries again next time
            break;
        }
        ok = rcSendAll(rcBuf, want);
        done += want;
    }
    return ok;
}

static bool cmdSaveDel(char *args)
{
    FS_Archive arch;
    char *path;
    u64 tid;
    Result res = rcOpenSave(args, &arch, &path, &tid);
    if (R_FAILED(res))
        return rcSaveErr(res);
    FS_Path fp;
    if (rcPath(path, 1, &fp, NULL))
    {
        res = FSUSER_DeleteFile(arch, fp);
        if (R_FAILED(res))
            res = FSUSER_DeleteDirectoryRecursively(arch, fp);
        if (R_SUCCEEDED(res))
            res = FSUSER_ControlArchive(arch, ARCHIVE_ACTION_COMMIT_SAVE_DATA, NULL, 0, NULL, 0);
    }
    FSUSER_CloseArchive(arch);
    return R_SUCCEEDED(res) ? rcPrintf("OK\n") : rcPrintf("ERR %08lx\n", res);
}

// ---------------------------------------------------------------- one check-in with the mini PC

static bool rcSession(bool woke)
{
    if (R_FAILED(miniSocInit()))
    {
        rcSetStatus("Network not ready");
        return false;
    }
    rcSocActive = true;
    rcAbort = false;

    if (!rcKeyed && rcHubIp == 0)   // no hub= line and no hub.txt: nothing to connect to yet
    {
        rcSetStatus("No hub set: add this 3DS on the dashboard");
        rcSocActive = false;
        miniSocExit();
        return false;
    }
    rcInPos = rcInLen = 0;
    u32 ip = rcHubIp;
    bool found = !rcKeyed || rcLookup(rcHost, &ip);
    rcSock = found ? socSocket(AF_INET, SOCK_STREAM, 0) : -1;
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(rcHubPort);
    addr.sin_addr.s_addr = htonl(ip);

    bool ok = false, bye = false;
    if (rcSock >= 0 && socConnect(rcSock, (struct sockaddr *)&addr, sizeof(addr)) == 0 && (!rcKeyed || rcSslOpen())
        && R_SUCCEEDED(FSUSER_OpenArchive(&rcArch, ARCHIVE_SDMC, fsMakePath(PATH_EMPTY, ""))))
    {
        FS_ProgramInfo app = {0};
        u32 pid = 0, flags = 0;
        u64 runningTid = R_SUCCEEDED(PMDBG_GetCurrentAppInfo(&app, &pid, &flags)) ? app.programId : 0;
        rcRunningTid = runningTid ? runningTid : (u64)-1;
        if (rcKeyed)
            ok = rcPrintf("HELLO RC3DS 18 %016llx %d %s %s\n", runningTid, woke ? 1 : 0, rcDevId, rcKey);
        else
            ok = rcPrintf("HELLO RC3DS 18 %016llx %d\n", runningTid, woke ? 1 : 0);

        while (ok && !bye && rcReadLine())
        {
            char *arg = strchr(rcLine, ' ');
            if (arg != NULL)
                *arg++ = 0;
            else
                arg = rcLine + strlen(rcLine);

            if (strcmp(rcLine, "LIST") == 0)        ok = cmdList(arg);
            else if (strcmp(rcLine, "STAT") == 0)   ok = cmdStat(arg);
            else if (strcmp(rcLine, "GET") == 0)    ok = cmdGet(arg);
            else if (strcmp(rcLine, "PUT") == 0)    ok = cmdPut(arg);
            else if (strcmp(rcLine, "READ") == 0)   ok = cmdRead(arg);
            else if (strcmp(rcLine, "MKDIR") == 0)  { rcMkdirs(arg); ok = rcPrintf("OK\n"); }
            else if (strcmp(rcLine, "DEL") == 0)
            {
                FS_Path fp;
                ok = rcPrintf(rcPath(arg, 0, &fp, NULL) && R_SUCCEEDED(FSUSER_DeleteFile(rcArch, fp)) ? "OK\n" : "ERR\n");
            }
            else if (strcmp(rcLine, "NOTE") == 0)   ok = cmdNote(arg);
            else if (strcmp(rcLine, "TITLES") == 0) ok = cmdTitles();
            else if (strcmp(rcLine, "SMDH") == 0)   ok = cmdSmdh(arg);
            else if (strcmp(rcLine, "INSTALL") == 0) ok = cmdInstall(arg);
            else if (strcmp(rcLine, "SLIST") == 0)  ok = cmdSaveList(arg);
            else if (strcmp(rcLine, "SGET") == 0)   ok = cmdSaveGet(arg);
            else if (strcmp(rcLine, "SPUT") == 0)   ok = cmdSavePut(arg);
            else if (strcmp(rcLine, "SDEL") == 0)   ok = cmdSaveDel(arg);
            else if (strcmp(rcLine, "SINFO") == 0)  ok = cmdSaveInfo(arg);
            else if (strcmp(rcLine, "UNINSTALL") == 0) ok = cmdUninstall(arg);
            else if (strcmp(rcLine, "RMDIR") == 0)  ok = cmdRmdir(arg);
            else if (strcmp(rcLine, "VCREAD") == 0) ok = cmdVcRead(arg);
            else if (strcmp(rcLine, "UPDATES") == 0) ok = cmdUpdates();
            else if (strcmp(rcLine, "VCWRITE") == 0) ok = cmdVcWrite(arg);
            else if (strcmp(rcLine, "DSCART") == 0) ok = cmdDsCart();
            else if (strcmp(rcLine, "DSREAD") == 0) ok = cmdDsRead(arg);
            else if (strcmp(rcLine, "DSWRITE") == 0) ok = cmdDsWrite(arg);
            else if (strcmp(rcLine, "FREE") == 0)
            {
                FS_ArchiveResource res = {0};
                if (R_SUCCEEDED(FSUSER_GetSdmcArchiveResource(&res)))
                    ok = rcPrintf("OK %llu\n", (u64)res.clusterSize * res.freeClusters);
                else
                    ok = rcPrintf("ERR\n");
            }
            else if (strcmp(rcLine, "STATUS") == 0)
            {
                strncpy(rcHubStatus, arg, sizeof(rcHubStatus) - 1);
                ok = rcPrintf("OK\n");
            }
            else if (strcmp(rcLine, "BYE") == 0)
            {
                bool okNext = false;
                u32 next = xstrtoul(arg, NULL, 10, false, &okNext);
                rcInterval = next < 10 ? 10 : next > 3600 ? 3600 : next;
                bye = true;
            }
            else
                ok = rcPrintf("ERR unknown\n");
        }
        FSUSER_CloseArchive(rcArch);
    }

    rcSslClose();
    if (rcSock >= 0)
    {
        struct linger linger = { .l_onoff = 1, .l_linger = 0 };
        socSetsockopt(rcSock, SOL_SOCKET, SO_LINGER, &linger, sizeof(linger));
        socClose(rcSock);
        rcSock = -1;
    }
    rcSocActive = false;
    miniSocExit();

    if (bye)
    {
        rcLastSync = osGetTime();
        rcSetStatus("Synced");
    }
    else
        rcSetStatus(rcAbort ? "Paused for sleep" : !found ? "Can't find the mini PC (no internet?)" : "Mini PC not reachable");
    return bye;
}

static void rcThreadMain(void)
{
    while (!isServiceUsable("ac:u") || !isServiceUsable("soc:U") || !isServiceUsable("fs:USER"))
    {
        if (preTerminationRequested)
            return;
        svcSleepThread(500 * 1000 * 1000LL);
    }
    svcSleepThread(10 * 1000 * 1000 * 1000LL);   // let HOME Menu finish starting
    rcLoadConfig();

    while (!preTerminationRequested)
    {
        if (rcEnabled && Wifi__IsConnected())
        {
            bool woke = rcWoke;
            rcWoke = false;
            rcLoadHub();
            bool synced = rcSession(woke);
            // a check-in cut short (the Wi-Fi just back after sleep, a dropped connection) is tried again by itself a
            // few times before the 3DS says the mini PC can't be reached: nobody should have to press sync again
            static const u32 retryAfter[3] = { 3, 8, 20 };   // seconds
            for (int attempt = 0; !synced && attempt < 3; attempt++)
            {
                if (rcAbort || preTerminationRequested || !rcEnabled || !Wifi__IsConnected())
                    break;
                rcSetStatus("Reconnecting...");
                svcSleepThread((s64)retryAfter[attempt] * 1000 * 1000 * 1000LL);
                if (rcAbort || preTerminationRequested)
                    break;
                rcLoadHub();
                synced = rcSession(woke);
            }
        }
        else
            rcSetStatus(rcEnabled ? "Waiting for Wi-Fi" : "Off");
        LightEvent_WaitTimeout(&rcKick, (s64)rcInterval * 1000 * 1000 * 1000LL);
    }
}

MyThread *RetroCloud__CreateThread(void)
{
    LightEvent_Init(&rcKick, RESET_ONESHOT);
    if (R_FAILED(MyThread_Create(&rcThread, rcThreadMain, rcThreadStack, sizeof(rcThreadStack), 60, CORE_SYSTEM)))
        svcBreak(USERBREAK_PANIC);
    return &rcThread;
}

void RetroCloud__OnSleepRequested(void)
{
    rcAbort = true;   // the session ends within RC_POLL_SLICE ms
}

void RetroCloud__OnWake(void)
{
    rcAbort = false;
    rcWoke = true;
    LightEvent_Signal(&rcKick);   // sync straight away: opening the lid is when new saves matter
}

bool RetroCloud__IsSoleSocketUser(void)
{
    // Rosalina denies sleep while sockets are in use. When the only user is this module, allow it:
    // the session is abandoned and the bridge simply tries again on the next check-in. Not while a save is being
    // written onto a game card: a write cut short would leave the cartridge with half a save.
    return rcSocActive && miniSocRefCount == 1 && !rcCartBusy;
}

// ---------------------------------------------------------------- Rosalina menu page

void RetroCloud__Menu(void)
{
    Draw_Lock();
    Draw_ClearFramebuffer();
    Draw_FlushFramebuffer();
    Draw_Unlock();

    u32 keys = 0;
    do
    {
        if (keys & KEY_A)
        {
            rcSetStatus("Syncing...");
            LightEvent_Signal(&rcKick);
        }
        if (keys & KEY_X)
        {
            rcEnabled = !rcEnabled;
            rcSaveConfig();
            LightEvent_Signal(&rcKick);
        }

        char last[32] = "not yet";
        if (rcLastSync != 0)
        {
            u64 s = rcLastSync / 1000;
            sprintf(last, "%02llu:%02llu", (s / 3600) % 24, (s / 60) % 60);
        }

        Draw_Lock();
        Draw_ClearFramebuffer();
        Draw_DrawString(10, 10, COLOR_TITLE, "Retro Cloud sync");
        u32 posY = 30;
        posY = Draw_DrawFormattedString(10, posY, COLOR_WHITE, "Sync:      %s", rcEnabled ? "on" : "off") + SPACING_Y;
        posY = Draw_DrawFormattedString(10, posY, COLOR_WHITE, "Status:    %s", rcStatus) + SPACING_Y;
        posY = Draw_DrawFormattedString(10, posY, COLOR_WHITE, "Last sync: %s", last) + SPACING_Y;
        if (rcHubStatus[0])
            posY = Draw_DrawFormattedString(10, posY, COLOR_WHITE, "Mini PC:   %s", rcHubStatus) + SPACING_Y;
        if (rcKeyed)
            posY = Draw_DrawFormattedString(10, posY, COLOR_WHITE, "Mini PC %s:%u (encrypted)", rcHost, rcHubPort) + SPACING_Y;
        else
            posY = Draw_DrawFormattedString(10, posY, COLOR_WHITE, "Mini PC address %lu.%lu.%lu.%lu:%u",
                                            (rcHubIp >> 24) & 0xFF, (rcHubIp >> 16) & 0xFF, (rcHubIp >> 8) & 0xFF, rcHubIp & 0xFF, rcHubPort) + SPACING_Y;
        posY += SPACING_Y;
        posY = Draw_DrawString(10, posY, COLOR_WHITE, "Saves sync by themselves about once a minute\nwhile the 3DS is awake on Wi-Fi, and as soon\nas it wakes up.") + SPACING_Y;
        posY += SPACING_Y;
        Draw_DrawString(10, posY, COLOR_WHITE, "A: sync now    X: turn sync on/off    B: back");
        Draw_FlushFramebuffer();
        Draw_Unlock();

        keys = waitInputWithTimeout(1000);
    }
    while (!(keys & KEY_B) && !menuShouldExit);
}
