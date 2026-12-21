# Postgres Gündem

PostgreSQL’in güvenlik duyurularını, etkilenen ve düzeltilen sürümleri, geliştirme notlarını ve eklentileri Türkçe gösteren tek sayfalık bülten. Haber kaynakları saatte bir kontrol edilir. Etkilenen sürüm ve yama bilgisi PostgreSQL’in yayımladığı kayıtlardan okunur. Ağ bağlantısı kesildiğinde son bülten okunabilir.

## Kendi kurulumunu takip et

**CVE raporları** (`/cve`) PostgreSQL, Patroni, etcd, HAProxy, PgBouncer, Keepalived, pgBackRest, pgBadger ve GitLab Community Edition (CE) için [CVSS ölçeğinde](https://www.first.org/cvss/v3.1/specification-document#Qualitative-Severity-Rating-Scale) yüksek (7,0–8,9) ve kritik (9,0–10) duyuruları listeler. Servisi seçip PostgreSQL için ana sürümü (`16`) veya bakım sürümünü (`16.9`), diğer servisler için noktalı sürüm numarasını (`1.26.1`) girin. **Sürümler ve güncelleme** bölümünde sürüm aralığını, doğrulanabilen düzeltmeleri, gerekli yetki düzeyini ve kaynak bağlantılarını inceleyin.

PostgreSQL verileri saatte bir [resmî güvenlik dizininden](https://www.postgresql.org/support/security/) okunur. Yardımcı servisler başlangıçta ve ardından iki saatte bir [NVD API](https://nvd.nist.gov/developers/vulnerabilities) üzerinden kontrol edilir. Bir servis adının açıklamada geçmesi yeterli olmaz. Ürün ile sayısal sürüm aralığı NVD'nin CPE kayıtları veya CVE'yi yayımlayan kuruluşun yapılandırılmış verisiyle eşleşmelidir. PgBouncer için [sürüm notları](https://www.pgbouncer.org/changelog.html) da kontrol edilir. Eksik, tartışmalı veya henüz puanlanmamış kayıtlar kapsam dışında kalabilir. Boş liste güvenlik garantisi vermez. Dağıtımın geriye uyarladığı yamalar için paket sürümünü ayrıca doğrulayın.

**GitLab CE** için **Güvenlik → Servisler → GitLab CE** yolunu izleyin. Kurulu sürümü `19.5.5`, `19.5.5-ce.0` veya `19.5.5-ce.0.el9` biçiminde girebilirsiniz. Panel, CE ve CE/EE ortak duyurularını tarar. Yalnız Enterprise Edition'a veya GitLab Runner gibi ayrı ürünlere ait duyuruları dışarıda tutar. Sürüm filtresi ilgili aralığı ve doğrulanabilen yama sürümünü gösterir. NVD kaydında varsa [GitLab yama notlarına](https://docs.gitlab.com/releases/patches/) bağlantı verilir. Kurumunuzun GitLab sunucusuna erişim veya API anahtarı gerekmez.

**CVE mailleri** (`/cve#mailler`) bölümünde tek bir kaydın taslağını açın veya birden fazla CVE seçip toplu taslak oluşturun. Konuyu ve mesajı düzenleyebilir, kopyalayabilir veya alıcısız `.eml` olarak indirebilirsiniz. Her taslak CVE kaydını, PostgreSQL veya NVD duyurusunu, varsa yama bağlantısını ve önerilen giriş kontrollerini içerir. Panel şirket sistemlerine bağlanmaz, günlükleri okumaz ve e-posta göndermez.

**Red Hat VEX belgeleri** için [yayın dizininde](https://security.access.redhat.com/data/csaf/v2/vex/) bulunmayan kayıtlar Ayarlar’daki katalog kaynaklarında ayrı gösterilir. Panel bu kayıtları günlük olarak yeniden denetler. Bir belgenin eksik olması RHEL paketinin etkilenmediğini göstermez. Önceden doğrulanmış bir belgenin kaybolması veya dizinde listelenen bir belgenin alınamaması hata olarak gösterilir.

Mevcut `gundem.sqlite` ilk açılışta otomatik güncellenir. PostgreSQL ana sürümleri ve düzeltmeleri mevcut bülten kayıtlarından gelir. Diğer servislerin son doğrulanmış CVE ve sürüm bilgileri `service_cves` tablosunda, kontrol sonuçları `sources` tablosunda tutulur. Ana kaynak okunamazsa önceki kayıtlar korunur. Seçilen kurulu sürüm ve taslaktaki kişisel düzenlemeler tarayıcıda kalır. Düzenlemeleri saklamak için pencereyi kapatmadan önce taslağı indirin.

**Kurulum profilleri** sayfasında PostgreSQL sürümünü, dağıtımı, mimariyi ve kullandığın depoyu seç. Gerektiğinde RPM modül akışını ve kurulu paketin tam sürümünü gir. Birden fazla ortam tanımlayabilirsin. Paket ve eklentileri elle ekleyebilir veya sayfadaki salt okunur komutlarla hazırladığın dosyayı içe aktarabilirsin. Profiller ve dosya içeriği tarayıcında kalır. Ana sayfadaki **Beni etkileyenler** kartı seçtiğin ortam için geçerli kanıtları ve eksik bilgileri gösterir.

**Eklenti kataloğu** PostgreSQL 15 ve sonrasını, Debian, Ubuntu, RHEL, Rocky Linux, AlmaLinux ve Fedora için ARM64 ve x86-64 paketlerini izler. Projenin uyumluluk beyanı, dağıtımın güvenlik duyurusu ve seçilen depoda bulunan paket ayrı ayrı okunabilir. Aboneliğe bağlı bir kanalda doğrulama yapılamadığında durum kartta görünür. İlk katalog taraması panel açıldıktan sonra arka planda ilerler. Zaman damgası en son başarılı doğrulamayı gösterir.

**Geçiş raporu** iki bakım sürümü arasındaki kayıtlı notları toplar. Ana sürüm geçişlerinde aradaki her ana sürümün geçiş ve uyumsuzluk belgelerini, hedef serinin bakım notlarını ve profildeki eklentilerin uyumluluğunu gösterir. Koşulları özgün belgede de okuyabilirsin. Eksik belge varsa rapor sürüm numarasını listeler. Ana sayfadaki takvim planlı bakım tarihini ve seçili serinin destek sonunu gösterir.

**Duyuru değişiklikleri** daha önce okuduğun bir güvenlik kaydındaki etkilenen sürüm, düzeltme veya talimat değiştiğinde kırmızı uyarıyı yeniden açar. Kaydın eski ve yeni metnini karşılaştırabilirsin.

**Ayarlar → Tamamlanan çeviriler** bölümünde yönetici parolanızla oturum açtıktan sonra çeviri belleğindeki özgün metinleri ve Türkçe karşılıklarını arayabilirsiniz. Elle onaylanmış çeviriler güncellemelerde korunur.

**Yönetici ayarları** üzerinden hatalı çevirinin özgün metnini ve varsa model önerisini inceleyebilirsin. Teknik denetim uyarısı kalan bir metni onaylamak için gerekçeni gir. Onaylanan Türkçe aynı kaynak dilinde aynı metne uygulanır. Ayarlar → Katalog kaynakları ve yedekler bölümünde otomatik onayları, yayıncı kayıtlarını ve doğrulama nedenini görebilir, gerektiğinde onayı geri alabilirsin. Reddettiğin bir adres sonraki keşifte de reddedilmiş kalır. Paket ve haber denetimleri arka planda çalışır. Panel yazılımının yeni sürümü için **Şimdi denetle** kullanılır.

**Günlük kaynak keşfi** resmî ayna listelerini ve PGXN’in eklenti ve dağıtım dizinlerini her 24 saatte bir kontrol eder. Güncellemeden önce birikmiş adaylar da sırayla işlenir. APT aynalarında yayıncı imzası, dağıtım kanalı ve mimari denetlenir. RPM aynalarında resmî metalink özeti veya imzalı depo kaydı ile yayıncının aynı depoya ait özeti doğrulanır. PGXN proje haberleri için eklentinin kayıtlı dağıtımı, yayıncının bildirdiği depo ve GitHub’ın kararlı sürüm sayfası eşleştirilir. Proje sürümleri GitHub REST kotasını kullanmadan okunur. Proje GitHub’da kararlı sürüm yayımlamamışsa yönetici ekranında bu durum gösterilir. PGXN’de yayımlanan eklenti sürümü katalogda ayrıca görünür. Birincil kaynağa erişilemediğinde doğrulanmış yedek kullanılır. Yeterli kanıt toplanamayan aday bekler. Kanıt geçici bir ağ hatası yüzünden yenilenemezse bir saat sonra yeniden denenir. Otomatik onay yalnız son başarılı kanıtın üzerinden yedi gün geçene kadar korunur. İmza veya kaynak kimliği uyuşmazsa onay geri çekilir. Keşif için ek model indirilmez.

**Bakım sürümü arşivi** PostgreSQL 15 ve sonraki ana sürümlerin yayımlanmış bakım notlarını ilk kurulumda ve eski panelden geçişte toplar. **Sürüm sürüm bakım notlarını oku** bağlantısında ana sürümü ve bakım sürümünü seçin. Her sürüm sayfasında geçiş talimatları, düzeltilen sorunlar ve resmî belge bağlantısı bulunur. Yerel çeviriler hazır oldukça özgün paragrafların yanında saklanır. Panel eksik sayfaları sonraki taramalarda tamamlar. Arşivdeki sürüm belgelerini de haftalık olarak sırayla yeniden okur ve değişen metinleri kaydeder.

**Dış basın** sekmesi yayıncı, özgün dil ve tarihle birlikte topluluk haberlerini gösterir. PostgreSQL topluluğunun iki yayıncı dizini her gün taranır. Doğrudan yayın akışları, Planet ve 18 bölgesel Google Haberler araması ilk açılışta ve ardından yedi günde bir taranır. İlk tarama son 365 günü aylık aralıklara böler. Açık ay haftalık denetlenir ve ay kapandığında son günleri de taranır. Arama kapsamı yayıncıların ve haber dizininin sunduğu sonuçlara bağlıdır. Her görevin zamanı SQLite’a kaydedilir. Başarısız olan görev bir saat sonra yeniden denenir. Arama sonuçlarındaki yeni yayıncılar aday listesine girer. Haber yayımlamak için yayıncının bilinen kaynaklar veya topluluk dizinleriyle eşleşmesi gerekir. Dizinlerden çıkan yayıncılar için üç haftalık doğrulama süresi vardır. [Planet kaynak dizini](https://planet.postgresql.org/feeds.html) · [Uluslararası topluluklar](https://www.postgresql.org/community/international/)

**Geliştirme günlüğü → Dış kaynaklardan eklenti ve teknoloji haberleri** bölümünde PostGIS, Citus ve CloudNativePG yayınları yer alır. Panel bu projelerin site haritalarından makale adreslerini bulur, makaleyi yayıncının kendi alanında açar ve yayın tarihini kontrol eder. Bir yıllık izleme aralığındaki makaleler haftalık olarak tekrar denetlenir. Adres açılmazsa tarama bir saat sonra yeniden denenir. Son doğrulanmış kopya arşivde okunabilir. [PostGIS](https://postgis.net/news/) · [Citus](https://www.citusdata.com/blog/) · [CloudNativePG](https://cloudnative-pg.io/blog/)

Başlangıç kaynakları arasında Crunchy Data, CYBERTEC, CloudNativePG, Dalibo, PostgreSQL Europe, JPUG, ITPUG, PostgreSQL Türkiye ve Fransızca Planète ağı bulunur. Yerel model başlığı ve akış özetini kaynak dilinden Türkçeye çevirir. Kaynağın sağladığı özgün metin, yayın adresi ve sonraki değişiklikler SQLite’ta kalır. Çeviri hazırlanırken veya teknik doğrulama başarısız olduğunda özgün metne erişilebilir. Haber akışında yalnız başlık varsa panel yalnız başlığı sunar. [Crunchy Data](https://www.crunchydata.com/blog) · [Planète PostgreSQL](https://www.postgresql.fr/planete) · [JPUG](https://www.postgresql.jp/)

SQLite her haberin özgün metnini ve doğrulanan Türkçe başlığını, özetini ve gövde bölümlerini birlikte saklar. Aynı kaynak dilindeki aynı metin başka bir haberde veya yeni revizyonda geçerse kayıtlı Türkçesi kullanılır. Bir bölüm değişirse yalnız o bölüm yeniden çevrilir. Eski kurulumun mevcut çevirileri ilk açılışta çeviri belleğine alınır.

v1.5.3 ilk açılışta `press_parts` tablosuna `part_kind` alanını ekler. Mevcut bölümlerin konumları ve onaylar korunur. Yeni makalelerde açıklamalar (`prose`) paragraf ve cümle sınırlarından bölünür. HTML `pre` blokları, tanınan SQL komutları ve psql çıktıları (`literal`) çeviri kuyruğuna girmeden saklanır. Eski bölümler (`legacy`) yeniden denenirken yarıda kesilmiş sorguların sınırları özgün makaleden belirlenir. Kaynak biçimlendirmesi kaybolmuşsa kodun tamamını otomatik tanımak her zaman mümkün olmayabilir.

Sorunlu bölüm özgün dilinde okunabilir. SQLite bu bölüm için son hatayı, deneme sayısını, son deneme zamanını ve sonraki denemenin zamanını saklar. İlk iki hatadan sonra 2 ve 15 dakika beklenir. Üçüncü hatadan sonra bölüm sorunlu olarak işaretlenir ve yedi gün sonra yeniden denenir. Model bağlantısı kesilirse deneme hakkı korunur. **Ayarlar → Çeviri hatalarının dağılımı** bölümünde resmî metinler, dış basın başlık ve özetleri ile makale gövdeleri için son hata nedenleri ve sayıları görünür. Ayarlar ayrıca yeniden deneme sırası gelen sorunlu kayıtların sayısını ve her kayıt için son deneme zamanını gösterir. İşlemdeki bir kayıt geçici olarak bekleyen çeviri sayısına dâhil olur. v1.5.6’ya geçişte sorunlu kayıtlar ilk açılışta bir kez öne alınır. Model bir kaynak cümlesini birkaç cümleyle çevirdiğinde, uzun sürüm notlarında bu gruplar satır sonlarıyla ayrılır. Yeniden başlatmada talimatlar kendi kaynak cümleleriyle karşılaştırılır. Son denemede model farklı bir talimat kullanır. Eksik SQL ifadeleri inceleme sırasında ayrıca gösterilir. Denetlenmiş bakım notları doğrudan Türkçe açılır. Diğer metinleri sunucudaki model arka planda işler. Sürüm notlarının kaynak metinleri ve Türkçe uyarlamaları için [PostgreSQL belge lisansı](licenses/PostgreSQL-Documentation.txt) geçerlidir. **Çevirileri yeniden dene** düğmesi bu denemeyi öne alır.

**Haber arama** kutusuna bir kelime, sürüm, CVE numarası veya SQL tanımlayıcısı yazın. Bülten ve dış basın kayıtları, eski sürümleri, özgün metinleri ve yerel Türkçe çevirileriyle aranır. Arama eşleşen bölümü gösterir ve o tarihte kaydedilen yerel makaleyi açar. Model başlık ve özetlerden sonra akışların sağladığı uzun metinleri parça parça çevirir. Yeni çeviriler hazır oldukça arama dizinine girer. Yalnız başlık sunan yayınlar için arşivde başlık ve kaynak bağlantısı bulunur.

**Haberlerin zaman aşımı yoktur.** Aylık arşivler kendiliğinden silinmez. İkinci diske taşıma aracı hedefteki kopyanın SHA-256 özetini, gzip bütünlüğünü ve SQLite veritabanını doğrular. [Eski uygulamayı durdurma, verileri koruyarak kurma ve diskte yer açma](deploy/depolama.md)

## Hetzner’de Docker ile temiz kurulum

Varsayılan çevirmen TranslateGemma 4B Q4_K_M, 40 DBA cümlesinin 38'inde teknik ve dil denetimlerini geçti. Önceki Riva modeli aynı denetimlerin 28'ini geçti. [Örnek çeviriler ve 4B modellerin bellek ayarları](release/translation-report.md)

Linux ARM64 veya x86-64, Docker Engine ve Compose v2 gerekir. Kurucu sunucudaki Bash, Python 3.9+, OpenSSL 3, curl ve tar araçlarını kullanır. Model sunucunun işlemcisiyle çalışır. Ağırlıkları bellek eşleme ile açar ve bir seferde bir metin çevirir. Model ve SQLite yeni sürümlerde de aynı sunucu klasörlerinde kalır.

**Hetzner sunucusuna doğrudan indirmek için** root terminalinde şu komutu çalıştırın. Kurucu v1.5.7 paketini doğrular, uygun yerel model varsa onu kullanır ve gerekirse modeli sunucuya indirir. İlk kurulumda panel yöneticisi için 6 ile 512 karakter arasında bir parola ister. Eski systemd paneli varsa hizmetlerini durdurur. Eski haber arşivi `/var/lib/postgres-gundem` altında kalır. Yeni Docker kurulumunun veri dizini `/srv/postgres-gundem/data` olur.

```bash
curl -fL --retry 3 https://github.com/EnezMutluoglu/postgres-gundem/releases/download/v1.5.7/hetzner-kur.sh -o /root/postgres-gundem-kur.sh && bash /root/postgres-gundem-kur.sh
```

Kurucu aynı Docker sunucusunda çalışan tek bir `cloudflare/cloudflared` bağlayıcısını otomatik seçer ve tünelin ağından paneli sınar. Birden fazla bağlayıcınız veya özel imajınız varsa `CLOUDFLARED_CONTAINER=konteyner-adı bash /root/postgres-gundem-kur.sh` kullanın. Mevcut Cloudflare rotasında **Type** değerini `HTTP`, **URL** değerini `postgres-gundem:8080` yapın. Bağlayıcı Compose ile yeniden oluşturuluyorsa aşağıdaki [Cloudflare Tunnel](#cloudflare-tunnel) ağ ayarını da uygulayın.

Root olarak aşağıdaki komutları çalıştırın. Adımlar v1.5.7 sürümüne sabitlenmiştir. İndirdiğiniz kurulum paketinin özetini sürüm sayfasındaki değerle de karşılaştırabilirsiniz. [Kararlı sürüm](https://github.com/EnezMutluoglu/postgres-gundem/releases/tag/v1.5.7)

```bash
set -e
cd /root
mkdir -p postgres-gundem-kurulum
cd postgres-gundem-kurulum
url=https://github.com/EnezMutluoglu/postgres-gundem/releases/download/v1.5.7
curl -fLO "$url/kurulum.tar.gz"
curl -fLO "$url/kurulum.tar.gz.sha256"
sha256sum -c kurulum.tar.gz.sha256
tar -xzf kurulum.tar.gz
cd container
bash get-model.sh
bash install.sh docker
```

Modeli başka makinede indirdiyseniz `bash get-model.sh /root/model.gguf` kullanın. Betik özeti denetler. Kurucu yönetici parolasını terminalde iki kez sorar. Panelin, veritabanının ve modelin sağlık kontrollerini bekler. GHCR erişimi kısıtlandığında kurucu aynı imajın GitHub Release içindeki imzalı bildirimle doğrulanan kopyasını kullanır. Sunucuda model eğitimi veya derleme yapılmaz.

Eski Hetzner Docker kurulumunda **Şimdi denetle** işlemi **HTTP 403 / rate limit exceeded** hatası veriyorsa root oturumunda aşağıdaki komutu bir kez çalıştırın. Betik sürüme sabitlenmiş paketi indirir, özetini doğrular ve yalnızca güncelleyici konteynerini yeniden başlatır. Bu sırada panel ve yerel model çalışmaya devam eder.

```bash
curl -fL --retry 3 https://github.com/EnezMutluoglu/postgres-gundem/releases/download/v1.5.7/hetzner-kur.sh -o /root/postgres-gundem-kur.sh && bash /root/postgres-gundem-kur.sh --sadece-guncelleyici
```

Ardından **Ayarlar → Şimdi denetle → Güncelle** adımlarını izleyin. Sonraki sürümleri de panelden denetleyebilirsiniz. Sürüm denetimi GitHub’ın herkese açık sürüm dosyalarını kullanır ve GitHub erişim anahtarı gerektirmez.

### Çalışan Hetzner panelinden geçiş

Eski kurulumda haber geçmişinizi korumak için yukarıdaki paketi açtıktan sonra `container` dizininde son iki komut yerine `bash hetzner-gecis.sh` çalıştırın. Model parçalarını önceden aktardıysanız `bash hetzner-gecis.sh /root/model-parcalari` kullanın. Betik önce modeli doğrular, eski servisleri durdurur, SQLite'ın doğrulanmış kopyasını ve aylık arşivleri aktarır. Yeni servisler sağlık kontrolünden geçince eski birimlerin otomatik başlangıcını kapatır. Ardından aşağıdaki Cloudflare rotasını değiştirin.

Eski uygulama ve haberler sırasıyla `/opt/postgres-gundem` ve `/var/lib/postgres-gundem` altında kalır. Alan açmadan önce yeni panelden haber geçmişini ve tünelden erişimi kontrol edin. Eski köprü gerekiyorsa `172.17.0.1:18080` adresiyle önceki kurulum için kullanılabilir. Geçiş yarıda kaldıysa betik hedef veritabanının üzerine yazmaz. Hatanın nedenini giderip kopya üzerinden devam etmek için eski servisleri durdurduktan sonra aynı dizinde `bash install.sh docker` çalıştırabilirsiniz.

### Modeli dosyadan kurma

Çevrimdışı model kurulumu için [v1.0.0 model paketindeki](https://github.com/EnezMutluoglu/postgres-gundem/releases/tag/v1.0.0) `model.gguf.part-00`, `model.gguf.part-01` ve `model-parts.sha256` dosyalarını aynı klasöre aktarın. Bu klasörde `sha256sum -c model-parts.sha256` çalıştırın. Kurulum dizininde `bash get-model.sh /root/model-parcalari` parçaları birleştirip modelin tamamını doğrular. Model Google TranslateGemma'nın GGUF uyarlamasıdır. [Model, dönüştürme bilgisi ve lisans](https://huggingface.co/Menterium/translategemma-4b-it-GGUF/tree/d1709f49e90452b9189e0144cc6826d199616921)

### Cloudflare Tunnel

Mevcut tüneli kullanın. `docker ps --format '{{.Names}}  {{.Image}}'` ile sunucuda çalışan bağlayıcı konteynerini bulun. Aşağıdaki komutta adı kendi çıktınızla değiştirin.

```bash
docker network connect postgres-gundem-origin BAGLAYICI_KONTEYNER_ADI
docker run --rm --network postgres-gundem-origin curlimages/curl:8.12.1 \
  -fsS http://postgres-gundem:8080/health/ready
```

Bağlayıcının mevcut Compose dosyasında aşağıdaki ağı **mevcut ağları koruyarak** bağlayıcı servisine ekleyin. Bağlayıcı başka bir konteynerin ağ alanını paylaşıyorsa ağı o alanın sahibi olan servise ekleyin. Böylece bağlayıcı yeniden oluşturulunca panelin ismini çözebilir.

```yaml
services:
  cloudflared:
    networks:
      - default
      - postgres-gundem-origin
networks:
  postgres-gundem-origin:
    external: true
```

Cloudflare’da mevcut tünelin **Published application** rotasını düzenleyin. **Type** için `HTTP`, adres için `postgres-gundem:8080` girin. Panel ve model host üzerinde port yayımlamaz. Model servisi internete çıkışı kapalı ağda çalışır. [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)

### Durum, disk ve geri dönüş

```bash
docker ps --filter name=postgres-gundem
docker logs --tail 30 postgres-gundem-updater
du -sh /srv/postgres-gundem/{data,arsiv,models,manager}
```

**Ayarlar** ekranında yerel yönetici parolasıyla oturum açın. Son taramayı, model durumunu, bekleyen çevirileri, arşivi ve kullanılabilir alanı görebilirsiniz. Panel yazılımı için sürüm denetimini yönetici başlatır. **Şimdi denetle** GitHub’daki son kararlı sürümü sorgular. Resmî PostgreSQL haberleri saatte bir taranır. **Güncelle** seçilen sürümü doğrular ve kurar. Panelin üzerinden Docker veya Podman komutu çalıştırılamaz. Tarayıcı çerezleri HTTPS gerektirir.

| Sunucu klasörü | İçerik |
| --- | --- |
| `data/` | SQLite veritabanı ve WAL dosyaları |
| `arsiv/` | Ayın ilk günü 03.15 UTC sonrasında alınan kalıcı sıkıştırılmış arşivler |
| `models/` | Salt okunur yerel model ağırlıkları |
| `manager/` | Etkin ve önceki sürüm, geri dönüş kopyası, kesintiye karşı işlem kaydı |
| `config/` | Yönetici parolasının özeti ve oturum anahtarı |

Yerel model 2,32 GiB tutar. Konteyner motoru açılmış imaj katmanlarını ayrıca saklar. SQLite veritabanı yeni haberler, çeviriler ve paket kataloğunun geçmişiyle büyür. Panel, depo dizinlerini işlerken geçici dosyaları aynı veri birimine yazar. Her aylık arşiv kopyası saklanır. Disk kullanımını yukarıdaki `du` komutuyla izleyebilir ve eski kopyaları ikinci diske taşıyabilirsiniz. Modeli içeren çevrimdışı kurulum dosyalarını sunucuda tutmak ayrıca 2,32 GiB yer gerektirir.

1 Aralık 2026 tarihli WSL kabul testinde yalnız katalog için boş bir veritabanıyla başlandı. 717 kaynaklık ilk geçiş 38 dakika 52 saniye sürdü. Geçici dosyalar dahil veri biriminin bu geçişte ölçülen en yüksek kullanımı 522,5 MiB oldu. v1.3.2’de Ubuntu aynalarını test yöneticisi olarak onaylayıp 18 kaydı tekrar denediğimizde 717 kaynağın tamamı doğrulandı. Yeniden deneme 7 dakika 47 saniye sürdü. Son durumda katalog 777 eklenti adı ve 159.540 güncel kayıt içeriyordu. SQLite 121,3 MiB, bu veritabanının gzip ile sıkıştırılmış örneği 21,6 MiB tuttu. Haber geçmişi, aylık arşivler, eski sürüme dönüş kopyası ve konteyner imajları ayrıca yer tutar. Ubuntu 22.04 ARM64 güvenlik deposunun 7,09 GiB içerik diziniyle yapılan ek testte panel imzalı veriyi akış halinde okurken yaklaşık 390 MiB geçici disk kullandı.

Güncellemede önce imaj ve model doğrulanır. Panel kısa süre durdurulur, SQLite’ın tutarlı kopyası alınır ve yeni sürüm başlatılır. Sağlık kontrolü başarısızsa önceki imajla ilişkili veritabanı geri yüklenir. Başarılı bir geçişi daha sonra elle geri aldığınızda veriler önceki geçiş anına döner.

Docker kurulumunda gerektiğinde SSH üzerinden önceki sürüme dönün.

```bash
(
  set -eu
  export PG_ROOT=/srv/postgres-gundem
  docker stop postgres-gundem-updater
  trap 'docker start postgres-gundem-updater >/dev/null' EXIT
  python3 "$PG_ROOT/controller/controller.py" rollback
)
```

Parolayı yenilemek için `python3 /srv/postgres-gundem/controller/admin-password.py` çalıştırın, ardından `docker restart postgres-gundem-web-1` ile web hizmetini yeniden başlatın.

## Podman ve Quadlet

RHEL ailesinde Podman **5.4+**, Quadlet, systemd, cgroup v2, Python 3.9+ ve OpenSSL 3 kullanın. Sistem düzeyindeki kurulumda yukarıdaki paketi root olarak açın ve son komutta `bash install.sh podman` çalıştırın. Servisler `postgres-gundem-web.service`, `postgres-gundem-model.service` ve `postgres-gundem-updater.service` olarak görünür.

Rootless kurulumda yönetici önce hizmet kullanıcısına alt UID/GID aralığı tanımlar ve `loginctl enable-linger KULLANICI` çalıştırır. Bu kullanıcıyla SSH oturumu açıp paketi kendi ev dizininde açın. Aynı kullanıcı olarak `bash get-model.sh` ve `bash install.sh podman` çalıştırın. Kalıcı klasör `~/.local/share/postgres-gundem` olur. `systemctl --user status postgres-gundem-web postgres-gundem-model postgres-gundem-updater` ile durumu inceleyin. Tunnel bağlayıcısı aynı kullanıcının Podman ağına bağlanmalıdır. SELinux etiketleri yalnızca projeye ayrılmış bind mount dizinlerinde ayarlanır.

Podman'da elle geri dönüş için ilgili düzeyde `postgres-gundem-updater` hizmetini durdurun, `PG_ROOT` değerini kurulum klasörüne ayarlayın ve `python3 "$PG_ROOT/controller/controller.py" rollback` çalıştırın. Ardından güncelleme hizmetini başlatın. Rootless kurulumda systemctl komutlarına `--user` ekleyin.

## Yeni sürüm yayımlama

`VERSION` ve `release/notes.txt` dosyalarını güncelleyin. Seçilen modelin sabit adresi ve özeti `deploy/container/model.json` içindedir. Testleri çalıştırıp karşılık gelen `vX.Y.Z` Git etiketini gönderin. GitHub Actions iki mimariyi kendi mimarisinde derler, test eder, GHCR imajlarını ve sürüm dosyalarını yayımlar. İmzalama anahtarı Actions sırrı `RELEASE_SIGNING_KEY` içindedir. Kurucu public anahtarı taşır. Güncelleyici, sabit depo ve anahtarla doğrulanmış sürüm bildirimindeki imaj kimliklerini kullanır.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
node --test tests/test_*.mjs
docker build -t postgres-gundem:local .
```

Panel kodu MIT lisanslıdır. Modelin üreticisi, kullanım koşulları ve dosya özeti model bildirimindedir. Yazı tiplerinin lisansları `static/fonts` altında bulunur. Fil logosu PostgreSQL projesine aittir. [PostgreSQL görsel kaynakları](https://www.postgresql.org/about/press/)

