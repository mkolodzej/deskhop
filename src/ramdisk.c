/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 * Copyright (c) 2025 Hrvoje Cavrak
 * Based on the TinyUSB example by Ha Thach.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */

#include "main.h"

#define NUMBER_OF_BLOCKS 4096
#define ACTUAL_NUMBER_OF_BLOCKS 128
#define BLOCK_SIZE       512

void tud_msc_inquiry_cb(uint8_t lun, uint8_t vendor_id[8], uint8_t product_id[16], uint8_t product_rev[4]) {
    strcpy((char *)vendor_id, "DeskHop");
    strcpy((char *)product_id, "Config Mode");
    strcpy((char *)product_rev, "1.0");
}

bool tud_msc_test_unit_ready_cb(uint8_t lun) {
    return true;
}

void tud_msc_capacity_cb(uint8_t lun, uint32_t *block_count, uint16_t *block_size) {
    *block_count = NUMBER_OF_BLOCKS;
    *block_size  = BLOCK_SIZE;
}

bool tud_msc_start_stop_cb(uint8_t lun, uint8_t power_condition, bool start, bool load_eject) {
    return true;
}

/* Return the requested data, or -1 if out-of-bounds */
int32_t tud_msc_read10_cb(uint8_t lun, uint32_t lba, uint32_t offset, void *buffer, uint32_t bufsize) {
    const uint8_t *addr = &ADDR_DISK_IMAGE[lba * BLOCK_SIZE + offset];

    if (lba >= NUMBER_OF_BLOCKS)
        return -1;

    /* We lie about the image size - actually it's 64 kB, not 512 kB, so if we're out of bounds, return zeros */
    else if (lba >= ACTUAL_NUMBER_OF_BLOCKS)
        memset(buffer, 0x00, bufsize);

    else
        memcpy(buffer, addr, bufsize);

    return (int32_t)bufsize;
}

/* We're writable, so return true */
bool tud_msc_is_writable_cb(uint8_t lun) {
    return true;
}

_Static_assert(STAGING_PAGES_CNT / (FLASH_SECTOR_SIZE / FLASH_PAGE_SIZE) <= 64,
               "uf2_sector_erased bitmap requires <= 64 staging sectors");

static uint8_t  uf2_received[STAGING_PAGES_CNT / 8];
static uint64_t uf2_sector_erased = 0;
static uint16_t uf2_received_cnt = 0;

static void reset_uf2_staging(void) {
    memset(uf2_received, 0, sizeof(uf2_received));
    uf2_sector_erased = 0;
    uf2_received_cnt = 0;
}

/* Staged firmware write routine: accepts 512-byte UF2 blocks (in any order) into FW_STAGING,
   erasing each 4 KB sector exactly once before its first page write, verifies CRC32 + metadata
   magic, and only then commits FW_STAGING -> FW_RUNNING. */
int32_t tud_msc_write10_cb(uint8_t lun, uint32_t lba, uint32_t offset, uint8_t *buffer, uint32_t bufsize) {
    uf2_t *uf2 = (uf2_t *)&buffer[0];

    if (lba >= NUMBER_OF_BLOCKS)
        return -1;

    /* Do not parse a partial MSC write as a UF2 block. */
    if (bufsize < sizeof(uf2_t))
        return -1;

    /* If we're not detecting UF2 magic constants, we have nothing to do... */
    if (uf2->magicStart0 != UF2_MAGIC_START0 || uf2->magicStart1 != UF2_MAGIC_START1 || uf2->magicEnd != UF2_MAGIC_END)
        return (int32_t)bufsize;

    /* Reject malformed or non-DeskHop-sized blocks before writing to the staging slot. */
    if (uf2->payloadSize != FLASH_PAGE_SIZE ||
        uf2->blockNo >= STAGING_PAGES_CNT ||
        uf2->numBlocks != STAGING_PAGES_CNT ||
        uf2->targetAddr != (uint32_t)ADDR_FW_RUNNING + uf2->blockNo * FLASH_PAGE_SIZE)
        return -1;

    if (!global_state.fw.msc_upgrade_in_progress) {
        reset_uf2_staging();
        global_state.fw.msc_upgrade_in_progress = true;
    }

    uint32_t page_offset = uf2->blockNo * FLASH_PAGE_SIZE;
    uint32_t flash_addr  = (uint32_t)ADDR_FW_STAGING + page_offset - XIP_BASE;
    uint8_t  bit         = (uint8_t)(1u << (uf2->blockNo & 7u));

    /* If this block was already written in the current session, ignore identical retries;
       if the payload differs, treat it as a fresh upload and restart staging cleanly. */
    if ((uf2_received[uf2->blockNo >> 3] & bit) != 0u) {
        if (memcmp(ADDR_FW_STAGING + page_offset, &buffer[32], FLASH_PAGE_SIZE) == 0) {
            watchdog_update();
            return (int32_t)bufsize;
        }
        reset_uf2_staging();
    }

    /* Erase the 4 KB sector once before programming any page within it (out-of-order safe) */
    uint32_t sector_idx = uf2->blockNo >> 4;
    if ((uf2_sector_erased & (1ULL << sector_idx)) == 0ULL) {
        uint32_t sector_addr = (uint32_t)ADDR_FW_STAGING + sector_idx * FLASH_SECTOR_SIZE - XIP_BASE;
        erase_flash_sector(sector_addr);
        uf2_sector_erased |= (1ULL << sector_idx);
    }

    program_flash_page(flash_addr, &buffer[32]);

    uf2_received[uf2->blockNo >> 3] |= bit;
    uf2_received_cnt++;

    if (uf2_received_cnt == STAGING_PAGES_CNT) {
        uint32_t staged_crc = calc_crc32(ADDR_FW_STAGING, STAGING_IMAGE_SIZE - FLASH_SECTOR_SIZE);
        bool ok = commit_staged_firmware(&global_state, staged_crc);
        reset_uf2_staging();
        global_state.fw.msc_upgrade_in_progress = false;
        if (!ok)
            restore_leds(&global_state);
    }

    /* Provide some visual indication that fw is being uploaded */
    toggle_led();
    watchdog_update();

    return (int32_t)bufsize;
}

/* This is a super-dumb, rudimentary disk, any other scsi command is simply rejected */
int32_t tud_msc_scsi_cb(uint8_t lun, uint8_t const scsi_cmd[16], void *buffer, uint16_t bufsize) {
    tud_msc_set_sense(lun, SCSI_SENSE_ILLEGAL_REQUEST, 0x20, 0x00);
    return -1;
}
