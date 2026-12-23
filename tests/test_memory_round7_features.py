"""
测试记忆系统第七轮新增功能：
1. 档案版本历史
2. 记忆遗忘机制
3. 记忆合并
4. API 端点验证
"""

import pytest
import sys
import os
import tempfile
import shutil
import json
import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_profile_version_history():
    """测试档案版本历史"""
    print("=" * 60)
    print("测试: 档案版本历史")
    print("=" * 60)

    from core.memory_profile import MemoryProfile

    tmpdir = tempfile.mkdtemp()
    profile_path = os.path.join(tmpdir, "profile.json")

    try:
        profile = MemoryProfile(profile_path=profile_path)

        # 初始版本
        assert profile.profile.version == 1

        # 更新几次
        profile.update_preference("food", "food_preference", "川菜")
        profile.update_preference("music", "music_preference", "摇滚")
        profile.add_habit("sleep", "23:00-07:00")

        # 检查版本历史
        versions = profile.get_version_history()
        print(f"  版本数: {len(versions)}")
        for v in versions:
            print(f"    v{v['version']}: {v['last_updated']}")

        assert len(versions) >= 3, f"Should have at least 3 versions, got {len(versions)}"

        # 测试恢复
        old_version = versions[0]["version"]
        success = profile.restore_version(old_version)
        assert success is True, "Should restore version successfully"
        print(f"  恢复版本 v{old_version}: ✅")

        # 验证恢复后的内容
        assert profile.profile.version > old_version, "Version should increment after restore"
        print(f"  当前版本: {profile.profile.version}")

        print("  ✅ 通过")

    finally:
        shutil.rmtree(tmpdir)


if __name__ == "__main__":
    results = {}
    results["档案版本历史"] = test_profile_version_history()
    results["记忆遗忘机制"] = test_memory_forget()
    results["记忆合并"] = test_memory_merge()
    results["记忆统计接口"] = test_memory_stats()

    print("\n" + "=" * 60)
    print("测试总结")
    print("=" * 60)
    for name, result in results.items():
        status = "✅ 通过" if result else "❌ 失败"
        print(f"  {name}: {status}")

    passed = sum(1 for v in results.values() if v)
    total = len(results)
    print(f"\n总计: {passed}/{total} 通过")
