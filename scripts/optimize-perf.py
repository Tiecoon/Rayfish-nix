#!/usr/bin/env python3
"""Apply low-latency and high-throughput performance patches to pinned Rayfish source.

Every patch is wire-compatible with upstream Rayfish (no ALPN or wire-struct
changes) and requires no Cargo.toml/Cargo.lock dependency changes.
"""

from pathlib import Path
import sys


def replace_exact(path: Path, target: str, replacement: str, label: str) -> None:
    text = path.read_text(encoding="utf-8")
    count = text.count(target)
    if count != 1:
        raise SystemExit(
            f"Expected exactly 1 match for {label} in {path}, found {count}"
        )
    path.write_text(text.replace(target, replacement, 1), encoding="utf-8")


def patch_mtu(root: Path) -> None:
    """Use 1280 MTU on macOS and iOS (matching Linux) to eliminate 2x mesh fragmentation."""
    tun_rs = root / "src/tun.rs"
    replace_exact(
        tun_rs,
        '#[cfg(target_os = "linux")]\n'
        'const PREFERRED_TUN_MTU: u16 = MIN_TUN_MTU;\n'
        '#[cfg(not(any(target_os = "linux", target_os = "android", target_os = "ios")))]\n'
        'const PREFERRED_TUN_MTU: u16 = TUN_MTU;',
        '#[cfg(any(target_os = "linux", target_os = "macos"))]\n'
        'const PREFERRED_TUN_MTU: u16 = MIN_TUN_MTU;\n'
        '#[cfg(not(any(target_os = "linux", target_os = "macos", target_os = "android", target_os = "ios")))]\n'
        'const PREFERRED_TUN_MTU: u16 = TUN_MTU;',
        "PREFERRED_TUN_MTU on macOS",
    )
    replace_exact(
        tun_rs,
        '    let device = unsafe { AsyncDevice::from_fd(raw_fd) }.context("open packet tunnel utun fd")?;\n'
        '    Ok(split_device(device, TUN_MTU))',
        '    let device = unsafe { AsyncDevice::from_fd(raw_fd) }.context("open packet tunnel utun fd")?;\n'
        '    #[cfg(target_os = "ios")]\n'
        '    let tunnel_mtu = MIN_TUN_MTU;\n'
        '    #[cfg(not(target_os = "ios"))]\n'
        '    let tunnel_mtu = TUN_MTU;\n'
        '    Ok(split_device(device, tunnel_mtu))',
        "open_packet_tunnel iOS MTU",
    )

    ios_tunnel = root / "ios/RayfishTunnel/PacketTunnelProvider.swift"
    replace_exact(
        ios_tunnel,
        "        settings.mtu = 1500\n",
        "        settings.mtu = 1280\n",
        "iOS PacketTunnelProvider MTU",
    )


def patch_apple_utun_no_zero_fill(root: Path) -> None:
    """Avoid zero-filling 1500 bytes per received packet on macOS batched utun."""
    apple_rs = root / "src/tun/apple.rs"
    replace_exact(
        apple_rs,
        "            buffers: (0..BATCH_SIZE)\n"
        "                .map(|_| BytesMut::zeroed(TUN_MTU as usize))\n"
        "                .collect(),",
        "            buffers: (0..BATCH_SIZE)\n"
        "                .map(|_| BytesMut::with_capacity(TUN_MTU as usize))\n"
        "                .collect(),",
        "apple utun initial buffers",
    )
    replace_exact(
        apple_rs,
        "                let replacement = BytesMut::zeroed(TUN_MTU as usize);\n"
        "                let mut bytes = replace(&mut self.buffers[index], replacement);\n"
        "                bytes.truncate(packet.len);",
        "                let replacement = BytesMut::with_capacity(TUN_MTU as usize);\n"
        "                let mut bytes = replace(&mut self.buffers[index], replacement);\n"
        "                // SAFETY: recvmsg_x initialized packet.len (<= TUN_MTU) bytes in spare capacity.\n"
        "                unsafe { bytes.set_len(packet.len); }",
        "apple utun packet replacement",
    )
    replace_exact(
        apple_rs,
        "    for index in 0..count {\n"
        "        buffers[index].resize(TUN_MTU as usize, 0);\n"
        "        iovs[index] = [\n"
        "            iovec {\n"
        "                iov_base: families[index].as_mut_ptr().cast(),\n"
        "                iov_len: families[index].len(),\n"
        "            },\n"
        "            iovec {\n"
        "                iov_base: buffers[index].as_mut_ptr().cast(),\n"
        "                iov_len: buffers[index].len(),\n"
        "            },\n"
        "        ];",
        "    for index in 0..count {\n"
        "        buffers[index].clear();\n"
        "        if buffers[index].capacity() < TUN_MTU as usize {\n"
        "            buffers[index] = BytesMut::with_capacity(TUN_MTU as usize);\n"
        "        }\n"
        "        iovs[index] = [\n"
        "            iovec {\n"
        "                iov_base: families[index].as_mut_ptr().cast(),\n"
        "                iov_len: families[index].len(),\n"
        "            },\n"
        "            iovec {\n"
        "                iov_base: buffers[index].spare_capacity_mut().as_mut_ptr().cast(),\n"
        "                iov_len: TUN_MTU as usize,\n"
        "            },\n"
        "        ];",
        "apple utun recv_batch spare_capacity",
    )


def patch_quic_transport(root: Path) -> None:
    """Tune QUIC initial RTT, ACK frequency extension, and initial congestion window."""
    transport_rs = root / "src/transport.rs"
    replace_exact(
        transport_rs,
        "    QuicTransportConfig::builder()\n"
        "        .congestion_controller_factory(Arc::new(\n"
        "            LossTolerantConfig::default().with_max_window(max_window),\n"
        "        ))",
        "    let mut ack_freq = iroh::endpoint::AckFrequencyConfig::default();\n"
        "    ack_freq\n"
        "        .ack_eliciting_threshold(iroh::endpoint::VarInt::from_u32(8))\n"
        "        .max_ack_delay(Some(std::time::Duration::from_millis(10)));\n"
        "    QuicTransportConfig::builder()\n"
        "        .initial_rtt(std::time::Duration::from_millis(100))\n"
        "        .ack_frequency_config(Some(ack_freq))\n"
        "        .congestion_controller_factory(Arc::new(\n"
        "            LossTolerantConfig::default().with_max_window(max_window),\n"
        "        ))",
        "QUIC initial_rtt and ack_frequency_config",
    )

    congestion_rs = root / "src/transport/congestion.rs"
    replace_exact(
        congestion_rs,
        "const INITIAL_WINDOW: u64 = 14_720;",
        "const INITIAL_WINDOW: u64 = 32 * 1024;",
        "LossTolerant INITIAL_WINDOW",
    )


def patch_conntrack_read_fastpath(root: Path) -> None:
    """Use a shared read lock for established conntrack lookups to eliminate TX/RX contention."""
    firewall_rs = root / "src/firewall.rs"
    replace_exact(
        firewall_rs,
        "        match self.conntrack.entry(*flow) {",
        "        // Read-lock fast path for established non-control packets (not TCP SYN/FIN/RST)\n"
        "        // and unsolicited inbound lookups. Avoids taking an exclusive DashMap shard\n"
        "        // write lock on every TX and RX packet while preserving exact timeout behavior.\n"
        "        if flow.proto != 6 || (info.tcp_flags & 0x07) == 0 {\n"
        "            match self.conntrack.get(flow) {\n"
        "                Some(entry) => {\n"
        "                    let now = Instant::now();\n"
        "                    match *entry {\n"
        "                        FlowState::Active { last_seen }\n"
        "                        | FlowState::HalfClosed { last_seen, .. }\n"
        "                            if now.saturating_duration_since(last_seen)\n"
        "                                < Duration::from_secs(1) =>\n"
        "                        {\n"
        "                            return true;\n"
        "                        }\n"
        "                        FlowState::Closing { .. } => {\n"
        "                            return direction == Direction::Out\n"
        "                                || entry.active(flow.proto, now);\n"
        "                        }\n"
        "                        _ => {}\n"
        "                    }\n"
        "                }\n"
        "                None if direction == Direction::In => return false,\n"
        "                None => {}\n"
        "            }\n"
        "        }\n"
        "        match self.conntrack.entry(*flow) {",
        "firewall conntrack read-lock fast path",
    )


def patch_forward_hotpath(root: Path) -> None:
    """Pool TX datagram tagging, amortize inbound lookups per batch, and skip unused Instant::now."""
    forward_rs = root / "src/forward.rs"
    replace_exact(
        forward_rs,
        "pub(crate) fn tag_datagram(handle: u16, payload: &[u8]) -> Bytes {\n"
        "    let mut buf = BytesMut::with_capacity(TAG_LEN + payload.len());\n"
        "    buf.extend_from_slice(&handle.to_be_bytes());\n"
        "    buf.extend_from_slice(payload);\n"
        "    buf.freeze()\n"
        "}",
        "pub(crate) fn tag_datagram(handle: u16, payload: &[u8]) -> Bytes {\n"
        "    const TX_POOL_CHUNK: usize = 64 * 1024;\n"
        "    thread_local! {\n"
        "        static TX_POOL: std::cell::RefCell<BytesMut> =\n"
        "            std::cell::RefCell::new(BytesMut::new());\n"
        "    }\n"
        "    let needed = TAG_LEN + payload.len();\n"
        "    TX_POOL.with(|cell| {\n"
        "        let mut pool = cell.borrow_mut();\n"
        "        if pool.capacity() < needed {\n"
        "            *pool = BytesMut::with_capacity(TX_POOL_CHUNK.max(needed));\n"
        "        }\n"
        "        pool.extend_from_slice(&handle.to_be_bytes());\n"
        "        pool.extend_from_slice(payload);\n"
        "        pool.split_to(needed).freeze()\n"
        "    })\n"
        "}",
        "pooled tag_datagram",
    )

    replace_exact(
        forward_rs,
        "            for datagram in batch.iter_mut().take(count).map(std::mem::take) {\n"
        "                if datagram.len() > MAX_PEER_DATAGRAM {\n"
        "                    stats.record_drop(DropReason::Malformed);\n"
        "                    continue;\n"
        "                }\n"
        "                if legacy && datagram.get(TAG_LEN) == Some(&0) {\n"
        "                    stats.record_drop(DropReason::Malformed);\n"
        "                    continue;\n"
        "                }\n"
        "                // Strip the network handle tag and resolve which network it names.\n"
        "                let Some((handle, _)) = untag_datagram(&datagram) else {\n"
        "                    stats.record_drop(DropReason::Malformed);\n"
        "                    continue;\n"
        "                };\n"
        "                // Resolve the arrival network from the handle in one lookup,\n"
        "                // which also enforces the in-band reachability wall: it returns\n"
        "                // `None` unless the handle maps to a network *we* currently share with\n"
        "                // this peer per our own roster. So the peer's handle table alone can't\n"
        "                // smuggle a datagram into a network we don't agree it belongs to.\n"
        "                let Some(network) = peers.resolve_inbound(&peer_ipv6, &conn, handle) else {\n"
        "                    stats.record_drop(DropReason::Spoof);\n"
        "                    continue;\n"
        "                };\n"
        "                // Reassemble only after validating membership, then run the same\n"
        "                // source-IP, firewall and SSH NAT checks as for whole packets.\n"
        "                let datagram = match reassembly.accept(datagram, tokio::time::Instant::now()) {\n"
        "                    Ok(Some(packet)) => packet,\n"
        "                    Ok(None) => continue,\n"
        "                    Err(reason) => {\n"
        "                        stats.record_drop(reason);\n"
        "                        continue;\n"
        "                    }\n"
        "                };\n"
        "\n"
        "                let peer_user = device_user_map.resolve(&peer_id);",
        "            let peer_user = device_user_map.resolve(&peer_id);\n"
        "            let mut cached_net: Option<(u16, smol_str::SmolStr)> = None;\n"
        "            for datagram in batch.iter_mut().take(count).map(std::mem::take) {\n"
        "                if datagram.len() > MAX_PEER_DATAGRAM {\n"
        "                    stats.record_drop(DropReason::Malformed);\n"
        "                    continue;\n"
        "                }\n"
        "                if legacy && datagram.get(TAG_LEN) == Some(&0) {\n"
        "                    stats.record_drop(DropReason::Malformed);\n"
        "                    continue;\n"
        "                }\n"
        "                // Strip the network handle tag and resolve which network it names.\n"
        "                let Some((handle, _)) = untag_datagram(&datagram) else {\n"
        "                    stats.record_drop(DropReason::Malformed);\n"
        "                    continue;\n"
        "                };\n"
        "                // Amortize inbound network resolution and idle-clock updates across\n"
        "                // packets sharing a handle within one read_many_datagrams batch.\n"
        "                let network = match &cached_net {\n"
        "                    Some((h, net)) if *h == handle => net.clone(),\n"
        "                    _ => match peers.resolve_inbound(&peer_ipv6, &conn, handle) {\n"
        "                        Some(net) => {\n"
        "                            cached_net = Some((handle, net.clone()));\n"
        "                            net\n"
        "                        }\n"
        "                        None => {\n"
        "                            stats.record_drop(DropReason::Spoof);\n"
        "                            continue;\n"
        "                        }\n"
        "                    },\n"
        "                };\n"
        "                // Fast path whole IPv4/IPv6 packets without calling Instant::now().\n"
        "                let datagram = if handle != 0\n"
        "                    && datagram.len() > TAG_LEN\n"
        "                    && matches!(datagram[TAG_LEN] >> 4, 4 | 6)\n"
        "                {\n"
        "                    datagram.slice(TAG_LEN..)\n"
        "                } else {\n"
        "                    match reassembly.accept(datagram, tokio::time::Instant::now()) {\n"
        "                        Ok(Some(packet)) => packet,\n"
        "                        Ok(None) => continue,\n"
        "                        Err(reason) => {\n"
        "                            stats.record_drop(reason);\n"
        "                            continue;\n"
        "                        }\n"
        "                    }\n"
        "                };",
        "inbound batch amortization and lazy Instant::now",
    )


def patch_fragment_reassembly(root: Path) -> None:
    """Use slice copy + word-level bitmap updates for non-overlapping fragment reassembly."""
    frag_rs = root / "src/forward/fragment.rs"
    replace_exact(
        frag_rs,
        "        for (pos, byte) in (offset..).zip(payload) {\n"
        "            let mask = 1u64 << (pos % 64);\n"
        "            if part.covered[pos / 64] & mask != 0 {\n"
        "                if part.packet[pos] != *byte {\n"
        "                    self.pending.remove(&key);\n"
        "                    return Err(malformed);\n"
        "                }\n"
        "            } else {\n"
        "                part.covered[pos / 64] |= mask;\n"
        "                part.packet[pos] = *byte;\n"
        "                part.received += 1;\n"
        "            }\n"
        "        }",
        "        let end = offset + payload.len();\n"
        "        let mut overlaps = false;\n"
        "        if offset < end {\n"
        "            let start_word = offset / 64;\n"
        "            let end_word = (end - 1) / 64;\n"
        "            for w in start_word..=end_word {\n"
        "                let lo = if w == start_word { offset % 64 } else { 0 };\n"
        "                let hi = if w == end_word { (end - 1) % 64 } else { 63 };\n"
        "                let mask = if lo == 0 && hi == 63 {\n"
        "                    u64::MAX\n"
        "                } else {\n"
        "                    ((1u64 << (hi - lo + 1)) - 1) << lo\n"
        "                };\n"
        "                if part.covered[w] & mask != 0 {\n"
        "                    overlaps = true;\n"
        "                    break;\n"
        "                }\n"
        "            }\n"
        "            if !overlaps {\n"
        "                part.packet[offset..end].copy_from_slice(payload);\n"
        "                for w in start_word..=end_word {\n"
        "                    let lo = if w == start_word { offset % 64 } else { 0 };\n"
        "                    let hi = if w == end_word { (end - 1) % 64 } else { 63 };\n"
        "                    let mask = if lo == 0 && hi == 63 {\n"
        "                        u64::MAX\n"
        "                    } else {\n"
        "                        ((1u64 << (hi - lo + 1)) - 1) << lo\n"
        "                    };\n"
        "                    part.covered[w] |= mask;\n"
        "                }\n"
        "                part.received += payload.len();\n"
        "            } else {\n"
        "                for (pos, byte) in (offset..).zip(payload) {\n"
        "                    let mask = 1u64 << (pos % 64);\n"
        "                    if part.covered[pos / 64] & mask != 0 {\n"
        "                        if part.packet[pos] != *byte {\n"
        "                            self.pending.remove(&key);\n"
        "                            return Err(malformed);\n"
        "                        }\n"
        "                    } else {\n"
        "                        part.covered[pos / 64] |= mask;\n"
        "                        part.packet[pos] = *byte;\n"
        "                        part.received += 1;\n"
        "                    }\n"
        "                }\n"
        "            }\n"
        "        }",
        "fast fragment reassembly",
    )


def patch_fq_codel_yield(root: Path) -> None:
    """Avoid unconditional yield_now() latency penalty on idle/sparse FQ-CoDel traffic."""
    fq_rs = root / "src/forward/fq_codel.rs"
    replace_exact(
        fq_rs,
        "        tokio::task::yield_now().await;\n"
        "    }\n"
        "    // Close before draining so racing producers cannot retain packets.",
        "        if queue.packets > 0 {\n"
        "            tokio::task::yield_now().await;\n"
        "        }\n"
        "    }\n"
        "    // Close before draining so racing producers cannot retain packets.",
        "fq_codel conditional yield_now",
    )


def patch_tun_channel_capacity(root: Path) -> None:
    """Increase TUN writer channel capacity to absorb multi-peer inbound bursts."""
    daemon_mod = root / "src/daemon/mod.rs"
    replace_exact(
        daemon_mod,
        "        let (new_tx, new_rx) = mpsc::channel::<Bytes>(256);",
        "        let (new_tx, new_rx) = mpsc::channel::<Bytes>(1024);",
        "tun_tx channel capacity",
    )


def patch_dns_resolver(root: Path) -> None:
    """Add bounded TTL-aware DNS response cache and 250ms hedged upstream failover."""
    dns_rs = root / "src/dns/resolver.rs"
    replace_exact(
        dns_rs,
        "    /// Per-name forwarding counters for [`LOOP_WINDOW`], kept only for names\n"
        "    /// sent to another mesh's resolver. See [`Resolver::loop_guard_allows`].\n"
        "    overlay_forwards: DashMap<SmolStr, (Instant, u32)>,",
        "    /// Per-name forwarding counters for [`LOOP_WINDOW`], kept only for names\n"
        "    /// sent to another mesh's resolver. See [`Resolver::loop_guard_allows`].\n"
        "    overlay_forwards: DashMap<SmolStr, (Instant, u32)>,\n"
        "    /// Bounded TTL-aware cache for forwarded off-mesh DNS answers.\n"
        "    cache: DashMap<(SmolStr, u16, u16, bool), (Instant, Vec<u8>)>,",
        "Resolver cache field",
    )
    replace_exact(
        dns_rs,
        "            overlay_forwards: DashMap::new(),\n"
        "            defer_off_mesh: AtomicBool::new(false),",
        "            overlay_forwards: DashMap::new(),\n"
        "            cache: DashMap::new(),\n"
        "            defer_off_mesh: AtomicBool::new(false),",
        "Resolver cache init",
    )
    replace_exact(
        dns_rs,
        "        self.tunnel_upstreams.store(addrs.map(Arc::new));",
        "        self.tunnel_upstreams.store(addrs.map(Arc::new));\n"
        "        self.cache.clear();",
        "Resolver cache clear on set_tunnel_upstreams",
    )
    replace_exact(
        dns_rs,
        "        self.upstreams.store(Arc::new(v));",
        "        self.upstreams.store(Arc::new(v));\n"
        "        self.cache.clear();",
        "Resolver cache clear on set_upstream_addrs",
    )
    replace_exact(
        dns_rs,
        "        let name = upstreams\n"
        "            .iter()\n"
        "            .any(|a| is_loopable_upstream(a.ip()))\n"
        "            .then(|| query_name(&query))\n"
        "            .flatten();\n"
        "        for up in upstreams.iter() {\n"
        "            // Skip another mesh's resolver once this name has been bounced off\n"
        "            // it, and fall through to the next upstream (a real server, if the\n"
        "            // capture found one) rather than feeding the loop another hop.\n"
        "            if is_loopable_upstream(up.ip()) && !self.loop_guard_allows(name.as_ref()) {\n"
        "                continue;\n"
        "            }\n"
        "            match forward_once(&query, *up, FORWARD_TIMEOUT).await {\n"
        "                Ok(resp) => return Some(resp),\n"
        "                Err(e) => tracing::debug!(upstream = %up, error = %e, \"upstream DNS query failed\"),\n"
        "            }\n"
        "        }\n"
        "        tracing::warn!(upstreams = ?upstreams.as_ref(), \"no DNS upstream answered\");\n"
        "        None",
        "        let has_loopable = upstreams.iter().any(|a| is_loopable_upstream(a.ip()));\n"
        "        let cache_key = if has_loopable { None } else { dns_cache_key(&query) };\n"
        "        if let Some(key) = cache_key.as_ref() {\n"
        "            if let Some(entry) = self.cache.get(key) {\n"
        "                if Instant::now() < entry.0 && entry.1.len() >= 12 && query.len() >= 2 {\n"
        "                    let mut resp = entry.1.clone();\n"
        "                    resp[0] = query[0];\n"
        "                    resp[1] = query[1];\n"
        "                    return Some(resp);\n"
        "                }\n"
        "            }\n"
        "        }\n"
        "        let name = has_loopable.then(|| query_name(&query)).flatten();\n"
        "        let candidates: Vec<SocketAddr> = upstreams\n"
        "            .iter()\n"
        "            .copied()\n"
        "            .filter(|up| !is_loopable_upstream(up.ip()) || self.loop_guard_allows(name.as_ref()))\n"
        "            .collect();\n"
        "        let answer = if candidates.len() >= 2 {\n"
        "            // Hedged failover: start querying the secondary upstream if the\n"
        "            // primary has not answered within 250ms, avoiding a 3s stall.\n"
        "            let first = forward_once(&query, candidates[0], FORWARD_TIMEOUT);\n"
        "            tokio::pin!(first);\n"
        "            let mut raced = match tokio::time::timeout(Duration::from_millis(250), &mut first).await {\n"
        "                Ok(Ok(resp)) => Some(resp),\n"
        "                Ok(Err(e)) => {\n"
        "                    tracing::debug!(upstream = %candidates[0], error = %e, \"upstream DNS query failed\");\n"
        "                    match forward_once(&query, candidates[1], FORWARD_TIMEOUT).await {\n"
        "                        Ok(resp) => Some(resp),\n"
        "                        Err(e2) => {\n"
        "                            tracing::debug!(upstream = %candidates[1], error = %e2, \"upstream DNS query failed\");\n"
        "                            None\n"
        "                        }\n"
        "                    }\n"
        "                }\n"
        "                Err(_) => {\n"
        "                    let second = forward_once(&query, candidates[1], FORWARD_TIMEOUT);\n"
        "                    tokio::pin!(second);\n"
        "                    tokio::select! {\n"
        "                        res = &mut first => match res {\n"
        "                            Ok(resp) => Some(resp),\n"
        "                            Err(e) => {\n"
        "                                tracing::debug!(upstream = %candidates[0], error = %e, \"upstream DNS query failed\");\n"
        "                                second.await.ok()\n"
        "                            }\n"
        "                        },\n"
        "                        res = &mut second => match res {\n"
        "                            Ok(resp) => Some(resp),\n"
        "                            Err(e) => {\n"
        "                                tracing::debug!(upstream = %candidates[1], error = %e, \"upstream DNS query failed\");\n"
        "                                first.await.ok()\n"
        "                            }\n"
        "                        },\n"
        "                    }\n"
        "                }\n"
        "            };\n"
        "            if raced.is_none() {\n"
        "                for &up in &candidates[2..] {\n"
        "                    match forward_once(&query, up, FORWARD_TIMEOUT).await {\n"
        "                        Ok(resp) => {\n"
        "                            raced = Some(resp);\n"
        "                            break;\n"
        "                        }\n"
        "                        Err(e) => tracing::debug!(upstream = %up, error = %e, \"upstream DNS query failed\"),\n"
        "                    }\n"
        "                }\n"
        "            }\n"
        "            raced\n"
        "        } else {\n"
        "            let mut ans = None;\n"
        "            for up in candidates {\n"
        "                match forward_once(&query, up, FORWARD_TIMEOUT).await {\n"
        "                    Ok(resp) => {\n"
        "                        ans = Some(resp);\n"
        "                        break;\n"
        "                    }\n"
        "                    Err(e) => tracing::debug!(upstream = %up, error = %e, \"upstream DNS query failed\"),\n"
        "                }\n"
        "            }\n"
        "            ans\n"
        "        };\n"
        "        if let Some(resp) = answer {\n"
        "            if let (Some(key), Some(ttl)) = (cache_key, dns_cache_ttl(&resp)) {\n"
        "                let now = Instant::now();\n"
        "                if self.cache.len() >= 512 && !self.cache.contains_key(&key) {\n"
        "                    self.cache.retain(|_, (exp, _)| now < *exp);\n"
        "                    if self.cache.len() >= 512 {\n"
        "                        self.cache.clear();\n"
        "                    }\n"
        "                }\n"
        "                self.cache.insert(key, (now + ttl, resp.clone()));\n"
        "            }\n"
        "            return Some(resp);\n"
        "        }\n"
        "        tracing::warn!(upstreams = ?upstreams.as_ref(), \"no DNS upstream answered\");\n"
        "        None",
        "Resolver forward cache and hedged failover",
    )
    replace_exact(
        dns_rs,
        "/// The first question's name in a DNS query, lowercased for comparison.\n"
        "fn query_name(query: &[u8]) -> Option<SmolStr> {",
        "fn dns_cache_key(query: &[u8]) -> Option<(SmolStr, u16, u16, bool)> {\n"
        "    if query.len() < 12 {\n"
        "        return None;\n"
        "    }\n"
        "    // Only cache standard recursive queries without CD (Checking Disabled).\n"
        "    let opcode = (query[2] >> 3) & 0x0f;\n"
        "    let rd = query[2] & 0x01 != 0;\n"
        "    let cd = query[3] & 0x10 != 0;\n"
        "    if opcode != 0 || !rd || cd {\n"
        "        return None;\n"
        "    }\n"
        "    let pkt = simple_dns::Packet::parse(query).ok()?;\n"
        "    if pkt.questions.len() != 1 {\n"
        "        return None;\n"
        "    }\n"
        "    let q = &pkt.questions[0];\n"
        "    let name = SmolStr::new(q.qname.to_string().to_ascii_lowercase());\n"
        "    let has_edns = pkt.opt().is_some();\n"
        "    Some((name, u16::from(q.qtype), u16::from(q.qclass), has_edns))\n"
        "}\n"
        "\n"
        "fn dns_cache_ttl(resp: &[u8]) -> Option<Duration> {\n"
        "    if resp.len() < 12 || resp.len() > MAX_DNS_PAYLOAD || (resp[2] & 0x02) != 0 {\n"
        "        return None;\n"
        "    }\n"
        "    let pkt = simple_dns::Packet::parse(resp).ok()?;\n"
        "    if pkt.rcode() != simple_dns::RCODE::NoError || pkt.answers.is_empty() {\n"
        "        return None;\n"
        "    }\n"
        "    let min_ttl = pkt.answers.iter().map(|rr| rr.ttl).min()?;\n"
        "    if min_ttl == 0 {\n"
        "        return None;\n"
        "    }\n"
        "    Some(Duration::from_secs(u64::from(min_ttl.clamp(1, 300))))\n"
        "}\n"
        "\n"
        "/// The first question's name in a DNS query, lowercased for comparison.\n"
        "fn query_name(query: &[u8]) -> Option<SmolStr> {",
        "Resolver DNS cache helpers",
    )


def patch_rootless_nodelay(root: Path) -> None:
    """Enable TCP_NODELAY on rootless proxy sockets to avoid 40-200ms Nagle stalls."""
    proxy_rs = root / "src/rootless/proxy.rs"
    replace_exact(
        proxy_rs,
        "                    Ok((client, _)) => {\n"
        "                        backoff.reset();\n"
        "                        client\n"
        "                    }",
        "                    Ok((client, _)) => {\n"
        "                        backoff.reset();\n"
        "                        let _ = client.set_nodelay(true);\n"
        "                        client\n"
        "                    }",
        "rootless proxy client TCP_NODELAY",
    )
    replace_exact(
        proxy_rs,
        "                    let mut local = tokio::time::timeout(HANDSHAKE_TIMEOUT, TcpStream::connect(target)).await??;\n"
        "                    copy_bidirectional(&mut stream, &mut local).await?;",
        "                    let mut local = tokio::time::timeout(HANDSHAKE_TIMEOUT, TcpStream::connect(target)).await??;\n"
        "                    let _ = local.set_nodelay(true);\n"
        "                    copy_bidirectional(&mut stream, &mut local).await?;",
        "rootless proxy local TCP_NODELAY",
    )


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: optimize-perf.py RAYFISH_SOURCE_DIR")
    root = Path(sys.argv[1])
    patch_mtu(root)
    patch_apple_utun_no_zero_fill(root)
    patch_quic_transport(root)
    patch_conntrack_read_fastpath(root)
    patch_forward_hotpath(root)
    patch_fragment_reassembly(root)
    patch_fq_codel_yield(root)
    patch_tun_channel_capacity(root)
    patch_dns_resolver(root)
    patch_rootless_nodelay(root)


if __name__ == "__main__":
    main()
