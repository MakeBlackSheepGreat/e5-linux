"""NX302J stock-DT-selected index-0 AW87xxx callback tests."""
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
HERE = Path(__file__).resolve().parent
DAPM = runpy.run_path(str(HERE / 'audio-dapm.py'))

def fixture():
    return '''
static u32 extral_iic_pa_en;
extern int gPA_type;
extern int aw87xxx_set_profile(int dev_index, char *profile);
static char *aw_profile[]={"Music","Off"};
static int hook_general_spk(int id, int on) {
 int gpio, mode;
 gpio=id; mode=on; return gpio+mode;
}
static int hook_general_spk_for_aw87xxx(int id, int on) {
 int ret = 0;
 if (on)
  ret = aw87xxx_set_profile(0, aw_profile[0]);
 else
  ret = aw87xxx_set_profile(0, aw_profile[1]);
 return HOOK_OK;
}
static struct sprd_asoc_ext_hook_map ext_hook_arr[] = {
 {"general_speaker", hook_general_spk, EN_LEVEL},
 {"hook_general_spk_for_aw87xxx", hook_general_spk_for_aw87xxx, !EN_LEVEL},
};
static int sprd_asoc_card_parse_hook(struct device *dev, struct sprd_asoc_ext_hook *ext_hook) {
 u32 extral_iic_pa=0;
 if (!of_property_read_u32(np, "extral-iic-pa", &extral_iic_pa)) {
  extral_iic_pa_en = extral_iic_pa;
  ext_hook->ext_ctrl[BOARD_FUNC_SPK] = ext_hook_arr[BOARD_FUNC_SPK].hook;
  return 0;
 }
 return -EINVAL;
}
'''
def body(source, signature):
    start=source.index(signature); begin=source.index('{',start); depth=0
    for i in range(begin,len(source)):
        if source[i]=='{': depth+=1
        elif source[i]=='}':
            depth-=1
            if depth==0: return source[begin:i+1]
    raise AssertionError('unterminated function')

class DapmSource(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.path=self.root/DAPM['RELATIVE']
        self.path.parent.mkdir(parents=True); self.path.write_text(fixture(),encoding='utf-8')
    def test_selected_index0_is_patched_and_index1_mapping_preserved(self):
        self.assertTrue(DAPM['apply'](self.root)); text=self.path.read_text(encoding='utf-8')
        self.assertEqual(text.count(DAPM['SET_DECL']),1); self.assertEqual(text.count(DAPM['SHOW_DECL']),1)
        selected=body(text,DAPM['HOOK']); other=body(text,DAPM['AW_HOOK'])
        for token in ('extral_iic_pa_en == 2','aw87xxx_show_current_profile(0)',
                      'on && profile && strcmp(profile, "Off")',
                      'aw87xxx_set_profile(0, on ? "Music" : "Off")',
                      'return ret < 0 ? ret : HOOK_OK;'):
            self.assertIn(token,selected)
        self.assertEqual(other, body(fixture(), DAPM['AW_HOOK']))
        self.assertIn('"general_speaker", hook_general_spk, EN_LEVEL',text)
        self.assertIn('ext_hook_arr[BOARD_FUNC_SPK].hook',text)
        self.assertTrue(DAPM['validate_source'](text)['covered'])
        snapshot=self.path.read_bytes(); self.assertFalse(DAPM['apply'](self.root)); self.assertEqual(snapshot,self.path.read_bytes())
    def test_duplicate_set_declaration_is_rejected(self):
        text=fixture().replace('extern int gPA_type;','extern int gPA_type;\n'+DAPM['SET_DECL'])
        self.path.write_text(text,encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'profile declaration exactly once'): DAPM['apply'](self.root)
    def test_marker_does_not_hide_missing_coverage(self):
        text=fixture().replace('int gpio, mode;','int gpio, mode;\n /* '+DAPM['MARKER']+' */')
        self.path.write_text(text,encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'Invalid NX302J DAPM hook coverage'): DAPM['apply'](self.root)

@unittest.skipUnless(shutil.which('cc'),'requires a native C compiler')
class DapmBehaviour(unittest.TestCase):
    def test_music_off_receiver_preservation_and_error_propagation(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); p=root/DAPM['RELATIVE']; p.parent.mkdir(parents=True); p.write_text(fixture(),encoding='utf-8')
            DAPM['apply'](root); callback=body(p.read_text(encoding='utf-8'),DAPM['HOOK'])
            src=root/'t.c'; src.write_text('''#include <assert.h>
#include <string.h>
#define HOOK_OK 0
static int extral_iic_pa_en=2; int writes,error; static char *current="Off";
char *aw87xxx_show_current_profile(int n){(void)n;return current;}
int aw87xxx_set_profile(int n,char *p){(void)n;writes++;if(error)return error;current=p;return 0;}
static int hook_general_spk(int id,int on) '''+callback+'''
int main(void){assert(hook_general_spk(0,1)==0&&!strcmp(current,"Music")&&writes==1);current="Receiver";assert(hook_general_spk(0,1)==0&&!strcmp(current,"Receiver")&&writes==1);assert(hook_general_spk(0,0)==0&&!strcmp(current,"Off")&&writes==2);error=-5;assert(hook_general_spk(0,1)==-5);return 0;}
''',encoding='utf-8')
            exe=root/'t'; subprocess.run(['cc','-std=c11','-Wall','-Wextra','-Werror','-Wno-unused-parameter',str(src),'-o',str(exe)],check=True); subprocess.run([str(exe)],check=True)
if __name__=='__main__': unittest.main()

