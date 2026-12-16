"""Patches mGBA's 3DS port so one build can be every game's own HOME Menu title.

A title is this mGBA with a romfs holding path.txt: the game to open (on the SD card, e.g. /roms/gba/Game.gba, or
carried in the title itself, e.g. romfs:/Game.gbc), then optionally a line "saves=<folder>" for where that game's
save goes (else mGBA's usual setting). A game in the romfs is read into memory, as mGBA's file access only reaches
the SD card.
When there is one, mGBA opens that game straight away instead of its file browser, and closing the game closes
the app. Without a path.txt it is plain mGBA. Settings, and so the save folder, are mGBA's usual /mGBA/config.ini.

Usage: python3 apply.py <mgba source folder>
"""
import os
import sys


def patch(path, old, new):
    with open(path, encoding="utf-8") as f:
        s = f.read()
    if s.count(old) != 1:
        sys.exit(f"{path}: expected one match for {old[:60]!r}, found {s.count(old)}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(s.replace(old, new))


root = sys.argv[1]

patch(os.path.join(root, "src", "platform", "3ds", "main.c"), "int main() {", r'''#include <stdio.h>
#include <string.h>

// Retro Cloud: the game this HOME Menu icon opens, from romfs:/path.txt ("sd:" in front is allowed), and where its
// save goes (an optional second line, "saves=<folder>")
char rcGamePath[PATH_MAX];
char rcSaveDir[PATH_MAX];

static void _rcReadGamePath(void) {
	rcGamePath[0] = '\0';
	rcSaveDir[0] = '\0';
	if (R_FAILED(romfsInit())) {
		return;
	}
	FILE* f = fopen("romfs:/path.txt", "r");
	if (f) {
		char line[PATH_MAX] = "";
		if (fgets(line, sizeof(line), f)) {
			line[strcspn(line, "\r\n")] = '\0';
			const char* p = line;
			if (strncmp(p, "sdmc:", 5) == 0) {
				p += 5;
			} else if (strncmp(p, "sd:", 3) == 0) {
				p += 3;
			}
			strncpy(rcGamePath, p, sizeof(rcGamePath) - 1);
			rcGamePath[sizeof(rcGamePath) - 1] = '\0';
			if (fgets(line, sizeof(line), f) && strncmp(line, "saves=", 6) == 0) {
				line[strcspn(line, "\r\n")] = '\0';
				strncpy(rcSaveDir, line + 6, sizeof(rcSaveDir) - 1);
				rcSaveDir[sizeof(rcSaveDir) - 1] = '\0';
			}
		}
		fclose(f);
	}
	if (strncmp(rcGamePath, "romfs:", 6) != 0) {
		romfsExit();   // a game carried in the title is read from it later
	}
}

int main() {''')

patch(os.path.join(root, "src", "platform", "3ds", "main.c"), "\tmGUIRunloop(&runner);", "\t_rcReadGamePath();\n\tmGUIRunloop(&runner);")

patch(os.path.join(root, "src", "feature", "gui", "gui-runner.c"),
      "\twhile (!runner->running || runner->running(runner)) {\n\t\tchar path[PATH_MAX];\n\t\tconst char* preselect",
      '''#ifdef __3DS__
	// Retro Cloud: a HOME Menu icon opens its one game, and closes when the game is closed
	extern char rcGamePath[];
	extern char rcSaveDir[];
	if (rcGamePath[0]) {
		if (rcSaveDir[0]) {
			mCoreConfigSetOverrideValue(&runner->config, "savegamePath", rcSaveDir);
		}
		mGUIRun(runner, rcGamePath);
		return;
	}
#endif
	while (!runner->running || runner->running(runner)) {
		char path[PATH_MAX];
		const char* preselect''')
# A game carried in the title (romfs:/...): read whole into memory (a GB or GBC game is at most 8 MB)
patch(os.path.join(root, "src", "util", "vfs.c"), "struct VFile* VFileOpen(const char* path, int flags) {\n",
      r"""struct VFile* VFileOpen(const char* path, int flags) {
#ifdef __3DS__
	if (strncmp(path, "romfs:/", 7) == 0) {   // Retro Cloud: the game inside its own 3DS title
		if ((flags & O_ACCMODE) != O_RDONLY) {
			return 0;
		}
		FILE* rf = fopen(path, "rb");
		if (!rf) {
			return 0;
		}
		fseek(rf, 0, SEEK_END);
		long size = ftell(rf);
		fseek(rf, 0, SEEK_SET);
		struct VFile* vf = 0;
		void* buf = size > 0 && size <= 0x2000000 ? malloc(size) : 0;
		if (buf && fread(buf, 1, size, rf) == (size_t) size) {
			vf = VFileMemChunk(buf, size);
		}
		free(buf);
		fclose(rf);
		return vf;
	}
#endif
""")

print("patched")
