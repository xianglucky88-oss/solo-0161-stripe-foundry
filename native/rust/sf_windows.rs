//! sf_windows.rs — 原生条带编码入口的 Rust 绑定（C ABI）。
//!
//! 与 `native/include/sf_windows.h` 对应。通过 `cargo` 以 `cdylib`/
//! `staticlib` 链接 `libsfwindows`，或在构建脚本中编译
//! `native/src/sf_windows.c` 与 `native/src/sha256.c`。
//! 本环境未安装 Rust 工具链，绑定按头文件逐一核对，未在本机编译。

#![allow(non_camel_case_types)]

use core::ffi::c_char;

pub const SF_STAGING_LIMIT_8K: u64 = 8192;
pub const SF_STAGING_LIMIT_32K: u64 = 32768;

pub const SF_OK: i32 = 0;
pub const SF_ERR_ARGUMENT: i32 = 1;
pub const SF_ERR_LAYOUT: i32 = 2;
pub const SF_ERR_BUDGET: i32 = 3;
pub const SF_ERR_WINDOW_COUNT: i32 = 4;
pub const SF_ERR_WINDOW_INVALID: i32 = 5;
pub const SF_ERR_STAGING: i32 = 6;
pub const SF_ERR_MANIFEST_CAPACITY: i32 = 7;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct sf_window_t {
    pub ptr: *mut u8,
    pub len: u64,
    pub stripe: u32,
    pub slot: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct sf_stats_t {
    pub native_staging_peak: u64,
}

extern "C" {
    pub fn sf_strerror(code: i32) -> *const c_char;
    pub fn sf_manifest_size(data: u32, parity: u32, width: u32, payload_size: u64) -> u64;
    pub fn sf_encode_windows(
        payload: *const u8,
        payload_size: u64,
        data: u32,
        parity: u32,
        width: u32,
        windows: *const sf_window_t,
        window_count: u64,
        staging_budget: u64,
        manifest: *mut c_char,
        manifest_cap: u64,
        manifest_len: *mut u64,
        stats: *mut sf_stats_t,
    ) -> i32;
}

/// 安全封装：为各逻辑槽预留的窗口（坐标齐全且唯一）一次填好并返回清单。
pub fn encode_windows(
    payload: &[u8],
    data: u32,
    parity: u32,
    width: u32,
    windows: &[sf_window_t],
    staging_budget: u64,
) -> Result<Vec<u8>, i32> {
    let need = unsafe { sf_manifest_size(data, parity, width, payload.len() as u64) };
    if need == 0 {
        return Err(SF_ERR_LAYOUT);
    }
    let mut manifest = vec![0u8; need as usize];
    let mut manifest_len = 0u64;
    let mut stats = sf_stats_t::default();
    let rc = unsafe {
        sf_encode_windows(
            payload.as_ptr(),
            payload.len() as u64,
            data,
            parity,
            width,
            windows.as_ptr(),
            windows.len() as u64,
            staging_budget,
            manifest.as_mut_ptr() as *mut c_char,
            manifest.len() as u64,
            &mut manifest_len,
            &mut stats,
        )
    };
    if rc != SF_OK {
        return Err(rc);
    }
    manifest.truncate(manifest_len as usize);
    Ok(manifest)
}
