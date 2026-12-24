// Purple Computer: changes one byte of a firmware setup variable, but only when
// it holds the expected value. Run by GRUB with: STORE OFFSET EXPECT VALUE (hex),
// plus the word "undo" when it is putting the original value back.
// guides/hidden-ahci-switch.md
#include <efi.h>
#include <efilib.h>

#define MAX_NAME 512
#define SUPPORT L"support@purplecomputer.org"

static BOOLEAN parse_hex(CHAR16 *s, UINTN *out)
{
    UINTN v = 0, digits = 0;

    if (s[0] == L'0' && (s[1] == L'x' || s[1] == L'X'))
        s += 2;
    for (; *s; s++, digits++) {
        CHAR16 c = *s;
        if (c >= L'0' && c <= L'9') v = v * 16 + (c - L'0');
        else if (c >= L'a' && c <= L'f') v = v * 16 + (c - L'a' + 10);
        else if (c >= L'A' && c <= L'F') v = v * 16 + (c - L'A' + 10);
        else return FALSE;
    }
    *out = v;
    return digits > 0 && digits <= 8;
}

// The last four words of the load options, after dropping a final "undo": GRUB
// passes only the arguments, the UEFI shell puts the program name first.
static BOOLEAN last_four_args(EFI_HANDLE image, CHAR16 *buf, UINTN cap, CHAR16 *argv[4], BOOLEAN *undo)
{
    EFI_LOADED_IMAGE *loaded;
    EFI_GUID proto = LOADED_IMAGE_PROTOCOL;
    UINTN len, i, argc = 0;

    if (EFI_ERROR(uefi_call_wrapper(BS->HandleProtocol, 3, image, &proto, (VOID **)&loaded))
        || !loaded->LoadOptions)
        return FALSE;
    len = loaded->LoadOptionsSize / sizeof(CHAR16);
    if (len >= cap)
        return FALSE;
    CopyMem(buf, loaded->LoadOptions, len * sizeof(CHAR16));
    buf[len] = 0;
    for (i = 0; i < len && buf[i]; i++) {
        if (buf[i] == L' ') {
            buf[i] = 0;
        } else if (i == 0 || buf[i - 1] == 0) {
            if (StrCmp(&buf[i], L"undo") == 0 || StrnCmp(&buf[i], L"undo ", 5) == 0) {
                *undo = TRUE;
                continue;
            }
            argv[0] = argv[1]; argv[1] = argv[2]; argv[2] = argv[3]; argv[3] = &buf[i];
            argc++;
        }
    }
    return argc >= 4;
}

// Same lookup as GRUB's setup_var: the first variable with this name, any GUID.
static BOOLEAN find_store(CHAR16 *want, CHAR16 *name, EFI_GUID *guid)
{
    UINTN size;

    name[0] = 0;
    for (;;) {
        size = MAX_NAME * sizeof(CHAR16);
        if (EFI_ERROR(uefi_call_wrapper(RT->GetNextVariableName, 3, &size, name, guid)))
            return FALSE;
        if (StrCmp(name, want) == 0)
            return TRUE;
    }
}

#define NEXT_INSTALL L"Press Enter to restart. Then start from the Purple Key\n    again and install Purple."
#define NEXT_RESTART L"Press Enter to restart."
#define NEXT_SUPPORT L"Email " SUPPORT L" and we will help.\n\n    Press Enter to restart."
#define UNCHANGED L"Nothing on this computer was changed.\n    " NEXT_SUPPORT

static VOID __attribute__((noreturn)) finish(CHAR16 *headline, CHAR16 *next)
{
    EFI_INPUT_KEY key;

    Print(L"\n    %s\n\n    %s\n\n", headline, next);
    uefi_call_wrapper(ST->ConIn->Reset, 2, ST->ConIn, FALSE);
    do {
        WaitForSingleEvent(ST->ConIn->WaitForKey, 0);
        uefi_call_wrapper(ST->ConIn->ReadKeyStroke, 2, ST->ConIn, &key);
    } while (key.UnicodeChar != CHAR_CARRIAGE_RETURN && key.UnicodeChar != CHAR_LINEFEED);
    uefi_call_wrapper(RT->ResetSystem, 4, EfiResetCold, EFI_SUCCESS, 0, NULL);
    for (;;)
        uefi_call_wrapper(BS->Stall, 1, 1000000);
}

EFI_STATUS efi_main(EFI_HANDLE image, EFI_SYSTEM_TABLE *systab)
{
    static CHAR16 options[256], name[MAX_NAME];
    CHAR16 *argv[4];
    BOOLEAN undo = FALSE;
    EFI_GUID guid;
    EFI_STATUS status;
    UINT32 attrs;
    UINTN offset, expect, value, size = 0;
    UINT8 *data;

    InitializeLib(image, systab);
    uefi_call_wrapper(ST->ConOut->ClearScreen, 1, ST->ConOut);

    if (!last_four_args(image, options, sizeof(options) / sizeof(options[0]), argv, &undo)
        || !parse_hex(argv[1], &offset) || !parse_hex(argv[2], &expect) || !parse_hex(argv[3], &value)
        || expect > 0xff || value > 0xff) {
        Print(L"    (Technical: usage: STORE OFFSET EXPECT VALUE)\n");
        finish(L"So sorry! Purple could not change the setting.", UNCHANGED);
    }
    if (!find_store(argv[0], name, &guid)) {
        Print(L"    (Technical: this computer has no %s setting.)\n", argv[0]);
        finish(L"So sorry! Purple could not change the setting.", UNCHANGED);
    }
    status = uefi_call_wrapper(RT->GetVariable, 5, name, &guid, &attrs, &size, NULL);
    data = status == EFI_BUFFER_TOO_SMALL ? AllocatePool(size) : NULL;
    if (!data || EFI_ERROR(uefi_call_wrapper(RT->GetVariable, 5, name, &guid, &attrs, &size, data))
        || offset >= size) {
        Print(L"    (Technical: %s is %d bytes, offset 0x%x cannot be read.)\n", name, size, offset);
        finish(L"So sorry! Purple could not change the setting.", UNCHANGED);
    }
    Print(L"    (Technical: %s 0x%x is 0x%02x.)\n", name, offset, data[offset]);
    if (data[offset] == value)
        finish(undo ? L"This computer already has its original setting." : L"This computer is already set up for Purple.",
               undo ? NEXT_RESTART : NEXT_INSTALL);
    if (data[offset] != expect) {
        Print(L"    (Technical: expected 0x%02x.)\n", expect);
        finish(L"So sorry! This computer's settings are not what Purple expected.", UNCHANGED);
    }

    data[offset] = (UINT8)value;
    status = uefi_call_wrapper(RT->SetVariable, 5, name, &guid, attrs, size, data);
    if (EFI_ERROR(status)) {
        Print(L"    (Technical: write refused, status 0x%lx.)\n", status);
        finish(L"So sorry! This computer did not accept the change.", UNCHANGED);
    }
    // Read it back: firmware can accept a write and still keep the old value.
    data[offset] = (UINT8)expect;
    if (EFI_ERROR(uefi_call_wrapper(RT->GetVariable, 5, name, &guid, NULL, &size, data)))
        finish(L"Purple changed the setting but could not check it.", NEXT_SUPPORT);
    if (data[offset] != value) {
        Print(L"    (Technical: write accepted, value still 0x%02x.)\n", data[offset]);
        finish(L"So sorry! This computer did not keep the change.", UNCHANGED);
    }
    Print(L"    (Technical: changed to 0x%02x.)\n", value);
    finish(undo ? L"Done! This computer's setting is back to how it was." : L"Done! This computer's setting is changed.",
           undo ? NEXT_RESTART : NEXT_INSTALL);
}
